"""Decide what to put in an application form field, from the profile.

This module is pure logic (no browser) so it can be unit-tested. The browser
layer extracts fields as dicts shaped like:

    {"id": "7", "kind": "select", "label": "Country", "required": True,
     "options": ["United States of America", "Canada"], "value": ""}

and asks `resolve_field` for an answer. Anything that can't be answered with
confidence is returned as `None` and left for Claude/the user.
"""

from __future__ import annotations

import contextlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, NamedTuple

from . import config
from .ats import ATS_NAMES
from .config import Profile, expand, question_core
from .formjs import FILLER, NUMBERED, PEOPLE, SURE
from .never import JOB_NEWS, _never_for_them

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "PR": "Puerto Rico",
}
_COUNTRY_ALIASES = [
    # (not only countries: a self-identification form's words for the same answer too)
    {"female", "woman"}, {"male", "man"},
    # a phone's type: Kforce's Taleo lists "Cellular Phone" for a profile's "Mobile"
    {"mobile", "cell", "cellular", "mobile phone", "cell phone", "cellular phone"},
    {"home", "home phone", "landline"}, {"work", "work phone", "business phone", "office phone"},
    {"united states", "united states of america", "usa", "us", "u s", "u s a", "america"},
    {"united kingdom", "uk", "great britain", "england"},
    {"netherlands", "the netherlands", "holland"},
    {"south korea", "korea republic of", "republic of korea", "korea"},
    {"taiwan", "taiwan province of china", "chinese taipei"},
    # a U.S. citizen, as export-control lists word it (ASM's "Citizen or National of the United States")
    {"u s citizen", "us citizen", "united states citizen", "citizen of the united states",
     "citizen or national of the united states", "u s citizen or national", "us citizen or national",
     "united states citizen or national"},
]
# "-- Please Select --" may have a value of its own ("0"); iCIMS's dashes are long ("— Make a Selection —")
_PLACEHOLDER_VALUES = re.compile(
    r"^([-\u2013\u2014]+\s*)?((please )?(select|choose|pick)( one| an? (option|item|value|answer|response|state|"
    r"country|year|month))?( (state|country|year|month|from (the )?list|below))?( \.\.\.|\.\.\.|…)?|"
    r"|(please )?make a selection|none selected|no selection)(\s*[-\u2013\u2014]+)?$|"
    r"^([-\u2013\u2014]+|mm/dd/yyyy|mm/yyyy)$|"  # "No Selection": SuccessFactors' empty dropdowns
    r"^(country|dial(l?ing)?|calling) code$",  # (Oracle's phone code list, nothing picked yet)
    re.I,
)
# whole words: "Yuma, AZ", "Yearly" and "Yesterday" aren't a yes
_YES = re.compile(r"^((yes|y|true|agreed?|i agree)\b|i am\b(?! not)|i do\b(?! not)|i will\b(?! not)|"
                  r"i have\b(?! not)|i can\b(?! not))", re.I)
_NO = re.compile(r"^(no|n|false|never|i am not|i do not|i don'?t|i will not|i won'?t|i have not|i haven'?t|"
                 r"i have never|i'?ve never|i can ?not|i can'?t)\b", re.I)
_FILLER = {"yes", "no", "y", "n", "i", "am", "a", "an", "the", "to", "for", "of", "in", "my", "and", "or", "is", "be",
           "this", "it", "up"}
PAGED_LIST_PAGE = 100  # entries SuccessFactors' paginated select lists at a time
PLACE_LIST_SLICE = 20  # a list of more places than this shows only some of them (a lookup's first page)
# Declining to answer, as each site and person words it ("Decline to self-identify", "I don't
# wish to answer", "I don't want to answer", "I choose not to disclose", "Prefer not to say",
# "Not specified"), on norm()'s text. Only a refusal to answer: "I do not wish to relocate" is
# an answer.
_ANSWERING = (r"(answer|respond|reply|disclose|say|state|specify|share|declare|indicate|identify|self identify|"
              r"provide (this|that|it|my|an answer|a response|th[ie]se?)\b)")
_DECLINE = re.compile(
    r"\bdeclin(e|ed|es|ing)\b"
    rf"|\b(not|don t|dont) (wish|want|care|like) to (be )?{_ANSWERING}"
    rf"|\b(prefers?|preferred|chooses?|chose|elect|opt|wish|rather) not (to )?{_ANSWERING}"
    # (SuccessFactors' lists at Pfeiffer Vacuum, run 56: "Prefers not to answer", "Not willing to answer")
    rf"|\b(not|un)( )?willing to {_ANSWERING}$"  # (and no more: "Not willing to share salary history" is an answer)
    r"|^(not specified|unspecified|not disclosed|undisclosed|not declared|undeclared|no answer|no response)$")


def norm(s: Any) -> str:
    s = str(s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9+ ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ı": "i", "ß": "ss",
                          "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE"})


def plain_letters(s: Any) -> str:
    """Words with none of their letters' accents ("José Núñez" is "Jose Nunez"): how many sites show a name back.
    (norm() drops an accented letter whole.)"""
    parts = unicodedata.normalize("NFKD", str(s if s is not None else ""))
    return "".join(c for c in parts if not unicodedata.combining(c)).translate(_LETTERS)


# Each state's name as norm() writes it, to its code: _aliases and _place_parts ask it of every choice in a list, and
# norm() of each name each time was most of the 100 ms a 241-choice list took (the review of Oct 15)
_STATE_BY_NAME = {norm(name): code.lower() for code, name in US_STATES.items()}


def _without_aside(text: Any) -> str:
    """A choice's own words, without the country after them: Workday names each self-identification choice with the
    form's country, "Undeclared (United States of America)" (probe 48, Oct 13). Only a country: "Unspecified (X)" is
    an answer (the review's)."""
    said = str(text or "")
    m = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", said, re.S)
    if m and (norm(m[2]) in _US_NAMES or _OTHER_COUNTRIES.fullmatch(norm(m[2]))):
        return m[1]
    return said


def is_decline(text: Any) -> bool:
    """A refusal to answer: a self-identification form's "I don't wish to answer", worded
    another way on every site."""
    return bool(_DECLINE.search(norm(text)) or _DECLINE.search(norm(_without_aside(text))))


def _only_declines(option: str) -> bool:
    """A choice that does nothing but decline: not onsemi's "I do not wish to Identify or I am
    not a Veteran", which is also the answer of someone who isn't a veteran."""
    return all(is_decline(part) for part in re.split(r"\bor\b", norm(_without_aside(option))) if part.strip())


def clean_label(label: str) -> str:
    # the form's marker, not the word in a question ("Sponsorship is not required for you?")
    label = re.sub(r"\(required\)|^\s*required\b[:\s]*|[\s:.-]*\brequired\s*[*:]?\s*$", " ", label or "", flags=re.I)
    label = label.replace("*", " ")
    label = re.sub(r"\(\s*(yes\s*/\s*no|y\s*/\s*n)\s*\)", " ", label, flags=re.I)  # "...license? (Yes/No)"
    label = re.sub(r"\s+", " ", label).strip(" :?")
    return label


def is_empty_value(value: Any) -> bool:
    if value is None or value is False:
        return True
    if isinstance(value, list):
        return not value
    return bool(_PLACEHOLDER_VALUES.match(str(value).strip()))


def polarity(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    s = str(value or "").strip()
    if _NO.match(s):
        return False
    if _YES.match(s):
        return True
    return None


_NEGATION = {"not", "non", "no", "never", "cannot", "can't", "don't", "doesn't", "didn't", "isn't", "aren't", "wasn't",
             "haven't", "hasn't", "won't"}
_SCOPE_END = {"(", ")", ",", ";", ":", "."}
_FUNCTION_WORDS = {"a", "an", "the", "i", "am", "is", "are", "was", "be", "of", "or", "and", "to", "as", "have", "has",
                   "had", "do", "does", "did", "will", "would", "my", "me", "any", "one", "more", "this", "that", "yes",
                   # ("not currently" is "currently not")
                   "for", "in", "on", "with", "at", "by", "currently", "presently", "now"}


def _said_and_denied(text: str) -> tuple[set[str], set[str]]:
    """The words a text says, and the ones it says are not so (from a "not" to the next comma
    or bracket): "Asian (Not Hispanic or Latino)" says "asian" and denies "hispanic", "latino"."""
    said: set[str] = set()
    denied: set[str] = set()
    negated = False
    for t in re.findall(r"[a-z0-9]+(?:'[a-z]+)?|[(),;:.]", str(text).lower().replace("\u2019", "'")):
        if t in _SCOPE_END:
            negated = False
        elif t in _NEGATION:
            negated = True
        elif t not in _FUNCTION_WORDS:
            (denied if negated else said).add(t)
    return said, denied


def _contradicts(answer: Any, option: str) -> bool:
    """The option says what the answer denies, or the other way round ("Not Hispanic or Latino"
    and "Hispanic/Latino", "I am not a protected veteran" and "Protected Veteran"), or denies
    more than the answer does: "Not a Veteran" for "I am not a protected veteran"."""
    said_a, denied_a = _said_and_denied(answer)
    said_o, denied_o = _said_and_denied(option)
    return bool(said_a & denied_o or denied_a & said_o or denied_a & denied_o and not denied_a <= denied_o)


# When the person could start, in the words setup offers (desk.html's SETUP_STARTS) or others like them: a wait from an
# offer, or at once; and what a choice says that is another start than it: a wait with a bound, or one from or after
# something else
_START_FROM_OFFER = re.compile(r"(?:\w+) (?:day|week|month)s? (?:after|from) (?:an |the |your )?(?:job )?offer")
_START_NOW = re.compile(r"(?:available )?immediately(?: available)?|right away|asap")
_ANY_WAIT = re.compile(r"\b(?:days?|weeks?|months?|years?|notice)\b")
_BOUNDED = re.compile(r"\b(?:more|over|less|fewer|under|before|least|longer|later)\b")
_ONLY_AFTER = re.compile(r"\b(?:after|following|upon|with|given|once|pending|subject|when|if|but|need|needs|must|"
                         r"requires?)\b(?! no\b)(?!.*\bno\b.*\bnotice\b).*\b(?:days?|weeks?|months?|years?|notice)\b"
                         r"|(?<!\bno )(?<!\bwithout )\bnotice\b(?!.*\bno\b)")


def _another_start(answer: Any, option: str) -> bool:
    """`answer` says when the person could start, and the option a different start: "Two weeks after an offer" is
    neither "Three weeks after an offer" nor "More than two weeks after an offer", nor one with no wait in it,
    "Immediately after an offer" (each shares most of its words, and was picked), and "Immediately" isn't "Immediately
    after two weeks' notice" (it is "Immediately, no notice required")."""
    said, other = norm(answer), norm(option)
    if _START_NOW.fullmatch(said):
        return bool(_ONLY_AFTER.search(other))
    if not _START_FROM_OFFER.fullmatch(said):
        return False
    if not _ANY_WAIT.search(other):
        return True
    want, got = _days(said), _days(other)
    return want is not None and (got is None or abs(got - want) > 3 or bool(_BOUNDED.search(other))
                                 or bool(_OTHER_START.search(other)))


_US_NAMES = {"united states", "united states of america", "usa", "us", "u s", "u s a"}


def _place_parts(s: Any) -> tuple[str, ...]:
    """A place's parts, a state as its code and without the country: "Phoenix, Arizona" and
    "Phoenix, AZ" are ('phoenix', 'az'); "Arizona, United States" and "US-AZ" are ('az',)."""
    raw = re.sub(r"^\s*usa?\s*-\s*", "", str(s), flags=re.I)
    out = []
    for part in re.split(r"\s*,\s*|\s+-\s+", raw):
        n = norm(part)
        if n:
            out.append(_STATE_BY_NAME.get(n, n))  # (a code stays itself)
    while out and out[-1] in _US_NAMES:
        out.pop()
    return tuple(out)


def _aliases(n: str) -> set[str]:
    out = {n}
    for group in _COUNTRY_ALIASES:
        if n in group:
            out |= group
    up = n.upper()
    if up in US_STATES:
        out.add(norm(US_STATES[up]))
    if n in _STATE_BY_NAME:
        out.add(_STATE_BY_NAME[n])
    return out


_DEGREES = [
    ("doctorate", r"\b(ph ?d|doctor(ate|al)?|d ?phil|ed ?d)\b"),
    # (each level in the bare singular too, "Bachelor", as Workday lists write it: the review of 0.3.175)
    ("master", r"\b(master(?: s|s)?|ms|m s|ma|m a|msc|meng|m eng|mba|m b a|mfa)\b"),
    ("bachelor", r"\b(bachelor(?: s|s)?|bs|b s|ba|b a|bsc|beng|b eng|bse|bsee|bsme)\b"),
    ("associate", r"\b(associate(?: s|s)?|aas|a a s)\b"),
    ("high_school", r"\b(high school|hs|h s|ged)\b"),
]


def _containing(want: str, normed: list[tuple[str, str]]) -> str | None:
    """The one option that contains `want` as whole words, or that it contains."""
    contains = [o for o, n in normed if want and within_words(want, n)]
    if len(contains) == 1:
        return contains[0]
    contained = [o for o, n in normed if n and within_words(n, want)]
    return contained[0] if len(contained) == 1 and not contains else None


def within_words(part: str, whole: str) -> bool:
    """`part` in `whole` as whole words ("TEL" isn't in "Intel", nor "ASM" in "ASML"), both norm()'s text (a regex per
    choice of a long list took a compile each). Never an empty `part`. (search._pick's too.)"""
    return bool(part) and f" {part} " in f" {whole} "


# A degree's kind within its level, each as written in full or abbreviated (on norm()'s text: "B.S." is "b s")
_DEGREE_KINDS = [
    ("bfa", r"bachelor of fine arts|\bb ?fa\b"), ("bba", r"bachelor of business administration|\bb ?ba\b"),
    ("mba", r"master of business administration|\bm ?ba\b"),
    ("aas", r"associate (degree )?of applied science|\ba ?a ?s\b"),
    ("bs", r"bachelor (degree )?of science|\bb ?sc?\b|\bbs[a-z]{1,3}\b"),
    ("ba", r"bachelor (degree )?of arts|\bb ?a\b"), ("ms", r"master (degree )?of science|\bm ?sc?\b|\bms[a-z]{1,3}\b"),
    ("ma", r"master (degree )?of arts|\bm ?a\b"), ("as", r"associate (degree )?of science|\ba ?s\b"),
    ("aa", r"associate (degree )?of arts|\ba ?a\b"),
]


def degree_kind(s: str) -> str | None:
    """A degree's kind (bs, ba, ms, mba ...) when its words name one; a bare "Bachelor's Degree" names none."""
    return next(iter(_degree_kinds(s)), None)


def _degree_kinds(s: str) -> list[str]:
    """Each kind a degree's words name: a list's "Bachelor's (BA/BS)" names two."""
    n = norm(s)
    return [kind for kind, pattern in _DEGREE_KINDS if re.search(pattern, n)]


def degree_key(s: str) -> str | None:
    n = norm(s)
    for key, pattern in _DEGREES:
        if re.search(pattern, n):
            return key
    return None


# Field names that a degree's abbreviation carries: "BSN" is a nursing degree, "BSEE" an electrical engineering one
_FIELD_ABBREVIATIONS = {
    "bsn": "nursing", "msn": "nursing", "bsee": "electrical engineering", "msee": "electrical engineering",
    "bsme": "mechanical engineering", "msme": "mechanical engineering", "bsce": "civil engineering",
    "bsed": "education", "bse": "engineering", "beng": "engineering", "meng": "engineering", "m eng": "engineering",
    "bsw": "social work", "msw": "social work", "bsba": "business administration", "adn": "nursing",
}
# (the kinds that are a field too: said only where the choice names no other degree beside them, "Masters/MBA")
_KINDS_WITH_A_FIELD = {"bba": "business administration", "mba": "business administration", "bfa": "fine"}
# Words of a degree's own name, or of how far it went, that name no field
_NO_FIELD = frozenset("""a an the of in and or with without to for on s degree degrees diploma ged level levels
    science sciences arts art applied general graduate graduated graduation undergraduate post postgraduate college
    university school high secondary complete completed completion earned obtained received attained holder have has
    some no not yes year years higher above more less than equal equivalent equivalency experience relevant related
    any other similar type program programme field major study professional technical vocational trade academic honors
    honours accelerated two four as aa aas bs ba bsc bas ms ma msc us associate associates bachelor bachelors master
    masters doctor doctorate doctoral doctors phd dphil edd etc foreign hons over junior med certificate awarded
    conferred discipline licenciatura gpa overall""".split())
# Words that are no field only as a whole phrase ("Doctor of Philosophy" is the PhD; "Arts in Philosophy" a field)
_NO_FIELD_PHRASES = re.compile(r"\b(?:doctor|doctorate) (?:of|in) philosophy\b|\bunited states(?: of america)?\b")
# A bracketed list of degrees' abbreviations ("(PhD, MD, JD)"): which ones a level holds, never a field
_DEGREE_LIST = re.compile(r"\((?:\s*(?:a\.?a\.?s?|a\.?s|b\.?a|b\.?s|m\.?a|m\.?s|m\.?b\.?a|m\.?ed|ph\.?\s?d|ed\.?d|"
                          r"m\.?d|j\.?d|etc)\.?\s*(?:[,/&]|\bor\b|(?=\))))+\)", re.I)


def _degree_words(said: str) -> set[str]:
    """The words of a degree (or a major) that name a field: what is left once its level, its kind and the words of a
    degree's own name are gone. An abbreviation that carries a field is spelled out first."""
    n = f" {_NO_FIELD_PHRASES.sub(' ', norm(_DEGREE_LIST.sub(' ', said)))} "
    # ("B.S.N." is norm()'s "b s n": single letters joined, then read as the abbreviation)
    n = re.sub(r"(?<= )(?:[a-z] ){2,}", lambda m: m[0].replace(" ", "") + " ", n)
    for short, spelled in _FIELD_ABBREVIATIONS.items():
        n = n.replace(f" {short} ", f" {spelled} ")
    kinds = _degree_kinds(n)
    for kind, spelled in _KINDS_WITH_A_FIELD.items():
        if kind in kinds:
            pattern = dict(_DEGREE_KINDS)[kind]
            rest = re.sub(pattern, " ", n)
            # (the short form alone: "Master of Business Administration" keeps its words, which name the field)
            if re.search(rf"(?<!\w){kind}(?!\w)", n):
                n = rest if degree_key(rest) else f"{rest} {spelled} "
    n = re.sub(r"\bph ?d\b|\bed ?d\b|\bd ?phil\b", " ", n)
    return {w for w in n.split() if len(w) > 1 and not w.isdigit() and w not in _NO_FIELD}


def _names_another_field(option: str, answer: str, major: str) -> bool:
    """Does a degree a form offers (or shows) name a field that is neither in the answer's words nor in the major
    ("Bachelor of Science and Nursing" for a Bachelor of Science in Business)? That one is another degree. A high school
    has no field. With no major known, only a field the answer itself names counts."""
    level = degree_key(option)
    if level in (None, "high_school"):
        return False
    return not _degree_words(option) <= _degree_words(answer) | _degree_words(major)


# A diploma's equivalents (on norm()'s text)
_GED = re.compile(r"\b(ged|equivalen\w*|hiset|tasc|hsed)\b")


def _same_schooling(want: str, option: str) -> bool:
    """Within the high-school level, a GED (or another equivalent) and a diploma are different schooling: a GED
    matches a choice that names one ("GED", "High School Diploma or Equivalent") or the bare level ("High School",
    the level most lists mean, which a GED is the equivalent of), never a diploma; a diploma one that says high
    school or a diploma, not an equivalent alone ("High School Equivalent (GED)"). Both on norm()'s text."""
    if degree_key(want) != "high_school":
        return True
    if _GED.search(want):
        return bool(_GED.search(option) or re.search(r"\bhigh school\b(?! diploma)", option))
    return bool(re.search(r"\bdiploma\b|\bhigh school\b(?! equivalen)", option))


# Schooling begun but not finished: "Some High School", "Some College", "Associate's (in
# progress)", "coursework toward a BSEE"
_PARTIAL_STUDY = re.compile(r"\b(some|less than|incomplete|partial(ly)?|attended|attending|coursework|toward|towards|"
                            r"in progress|enrolled|pursuing|unfinished|did not|not completed|no degree|"
                            # (a degree still to come: "BS (expected 2027)", the safety audit of Oct 12)
                            r"expected|anticipated|graduating|candidate|pending)\b")
_STUDY_WORDS = re.compile(r"\b(high school|college|university|degree|diploma|ged|graduate|coursework)\b")


def _partial_study(n: str) -> bool:
    return bool(_PARTIAL_STUDY.search(n) and (_STUDY_WORDS.search(n) or degree_key(n)))


def _partial_level(n: str) -> str | None:
    """What a partial study is of: "Some college" and "College coursework, no degree" are
    college; "Some high school", high school; "Associate's (in progress)", an associate's."""
    if not _partial_study(n):
        return None
    # ("PS-Post Secondary-No Degree": Knight-Swift's)
    return degree_key(n) or ("college" if re.search(r"\b(college|university|coursework|credits?|post ?secondary)\b", n)
                             else None)


_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _in_range(want: str, options: list[str]) -> str | None:
    """For a number, the option whose range holds it ("1-3", "3.0 - 3.49", "Less than 1 year",
    "More than 3 years", "5+", "3.5 and above"), when exactly one does."""
    if not re.fullmatch(r"\d+(?:\.\d+)?", want.strip()):
        return None
    x = float(want)
    holding = []
    for o in options:
        n = o.lower().replace(",", "")
        nums = [float(v) for v in _NUMBER.findall(n)]
        if not nums:
            continue
        # whole words: Oracle's ZIP "01022, Westover AFB, Hampden, MA" isn't "over 1022"
        if re.search(r"\b(less than|under|below|fewer than)\b", n):
            low, high, high_open = float("-inf"), nums[0], True
        elif re.search(r"\b(or less|or fewer|or below)\b", n) and len(nums) == 1:
            low, high, high_open = float("-inf"), nums[0], False
        elif re.search(r"\b(more than|over|greater than|above|or more|or higher|plus)\b|\+", n) and len(nums) == 1:
            low, high, high_open = nums[0], float("inf"), False
            if re.search(r"\b(more than|over|greater than)\b", n):
                low += 1e-9
        elif len(nums) >= 2:
            low, high, high_open = nums[0], nums[1], False
            if re.search(r"or higher|and above|or more", n):
                high = float("inf")
            elif high == int(high) and low == int(low) and "." not in n:
                high += 0.999  # "1-3 years" holds 3.5 years
        else:
            continue
        if low <= x and (x < high if high_open else x <= high):
            holding.append(o)
    return holding[0] if len(holding) == 1 else None


_CODE_WORD = re.compile(r"\+?\d+")


def _strip_codes(n: str) -> str:
    """Drop dial codes and bare numbers: '+1 united states of america' -> 'united states of america'."""
    return " ".join(t for t in n.split() if not _CODE_WORD.fullmatch(t))


class _Choice(NamedTuple):
    """What a stage of choose_option decided: `done`, with its `option` (None: none of them, the person's to say), or
    not, with the choices (`normed`: each with its words normalised) the next stages look among."""
    done: bool
    option: str | None
    normed: list[tuple[str, str]]


def same_words(a: Any, b: Any) -> bool:
    """The very same words, but for spaces and capitals: "C#" is not "C", as norm has it, nor one name in another
    script another."""
    return " ".join(str(a).split()).casefold() == " ".join(str(b).split()).casefold()


def choose_option(desired: Any, options: list[str], exact_only: bool = False, names: bool = False,
                  major: str = "") -> str | None:
    """Pick the option that best matches `desired`, or None if nothing does. With
    exact_only, only the same text (or an alias: AZ ~ Arizona) counts. With names (a school
    or an employer), one name must contain the other: sharing words isn't enough, since
    "University of Arizona" is not "Arizona State University". `major`: what a degree is in, where the caller knows
    it: a degree of another field is never picked."""
    opts = [o for o in options if o and not _PLACEHOLDER_VALUES.match(o.strip())]
    if not opts or desired is None or desired == "":
        return None
    if (same := next((o for o in opts if same_words(o, desired)), None)) is not None:
        return same
    want = norm(desired)
    if not want:  # (in a script norm drops whole: its very own spelling, or none of them)
        return None
    normed = [(o, norm(o)) for o in opts]
    exact = _aliases(want)
    bare = _strip_codes(want)  # (a number alone strips to nothing: no "loose" match then)
    wanted = exact | (_aliases(bare) if bare else set())

    # 1. exact, including aliases (AZ ~ Arizona, USA ~ United States of America), ignoring
    #    dial codes and flags ("🇺🇸 (+1) United States of America")
    hit = _exact_choice(desired, want, opts, normed, exact, wanted)
    if hit is not None:
        return hit
    if exact_only:
        return None
    if names:
        return _containing(want, normed)
    # never the opposite of the answer, when its own wording isn't among the choices: "Not
    # Hispanic or Latino" isn't "Hispanic/Latino", nor "I am not a protected veteran" "Protected Veteran"
    # (a decline's "not" is no denial: declines are matched as such below). Nor a refusal to
    # answer for someone who answered: "I do not want to answer" reads as a "no", and took
    # a plain "No" away from "No, I do not have a disability"
    declining = is_decline(desired)
    if not declining:
        normed = [(o, n) for o, n in normed if not _contradicts(desired, o) and not _only_declines(o)
                  and not _another_start(desired, o)]
        opts = [o for o, _ in normed]
    stage = _schooling_choices(want, normed)
    if stage.done:
        return stage.option
    normed = stage.normed

    # a number among ranges: "10" years -> "More than 3 years", a 3.8 GPA -> "3.50 - 4.00 or higher"
    ranged = _in_range(str(desired), opts)
    if ranged is not None:
        return ranged

    # 2. declines ("Decline to self-identify", "I don't wish to answer", ...): only ever another
    # decline, never a "No" ("I don't want to answer" isn't "I am not a protected veteran")
    if declining:
        return _decline_choice(normed)

    # 3. yes / no questions
    pol = polarity(desired)
    stage = _yes_no_choice(want, normed, pol)
    if stage.done:
        return stage.option

    # 4. degrees: "BS Electrical Engineering" ~ "Bachelor's Degree"
    stage = _degree_choice(want, normed, major)
    if stage.done:
        return stage.option
    normed = stage.normed

    # 5. one contains the other
    hit, contains = _containment_choice(want, wanted, normed)
    if hit is not None:
        return hit

    # 6. token overlap
    return _overlap_choice(want, normed, pol, contains)


def _exact_choice(desired: Any, want: str, opts: list[str], normed: list[tuple[str, str]], exact: set[str],
                  wanted: set[str]) -> str | None:
    """choose_option's first stage: the choice that is the answer word for word, else one an alias of it is (`exact`:
    the answer's aliases; `wanted`: those of the answer without its dial codes and numbers too), else the same place
    written another way. None where none is."""
    for o, n in normed:  # the same words first, then an alias ("U.S. Citizen" before "U.S. Citizen or National")
        if n == want:
            return o
    for o, n in normed:
        if n in exact or _aliases(n) & exact:
            return o
    loose = [o for o, n in normed
             if n in wanted or _aliases(n) & wanted or (bare_n := _strip_codes(n)) and bare_n in wanted]
    if len(loose) == 1:  # not when only a number told them apart ("Yes - 25%" / "Yes - 75%")
        return loose[0]
    # the same place, its state spelled the other way or its country added: "AZ" is "Arizona,
    # United States" and "US-AZ", "Phoenix, AZ" is "Phoenix, Arizona"
    place = _place_parts(desired)
    same_place = [o for o in opts if place and _place_parts(o) == place]
    if len(same_place) == 1:
        return same_place[0]
    return None


def _schooling_choices(want: str, normed: list[tuple[str, str]]) -> _Choice:
    """For an answer that is schooling (a degree, or a study under way): the choices narrowed to that schooling as it
    is, and the one that is the same study under way, however worded."""
    if degree_key(want) or _partial_study(want):
        # schooling as it is, never more nor less: "High School Diploma" isn't "Some High
        # School", and "Associate's (in progress)" isn't "Associate's Degree"
        partial = _partial_study(want)
        normed = [(o, n) for o, n in normed if not (degree_key(n) or _partial_study(n)) or _partial_study(n) == partial]
        # the one choice that is the same partial study, however worded: "Some college
        # coursework" is "Some College, No Degree"
        level = _partial_level(want)
        alike = [o for o, n in normed if level and _partial_level(n) == level]
        if len(alike) == 1:
            return _Choice(True, alike[0], normed)
    return _Choice(False, None, normed)


def _decline_choice(normed: list[tuple[str, str]]) -> str | None:
    """For a decline: another decline among the choices (one that only declines first), else None."""
    hits = sorted((o for o, _ in normed if is_decline(o)), key=lambda o: not _only_declines(o))
    return hits[0] if hits else None


def _yes_no_choice(want: str, normed: list[tuple[str, str]], pol: bool | None) -> _Choice:
    """For a yes or a no (`pol`): the choice that says it, by the words after the yes or no where several do."""
    if pol is not None:
        # the words after the yes or no first, among the answers that don't say the opposite:
        # "Yes, previously" is "I was PREVIOUSLY employed by ASM", not "I am CURRENTLY employed"
        detail = set(want.split()) - _FILLER
        near = sorted(((len(detail & set(n.split())), o) for o, n in normed if polarity(o) is not (not pol)),
                      key=lambda x: -x[0])
        if near and near[0][0] > 0 and (len(near) == 1 or near[0][0] > near[1][0]):
            return _Choice(True, near[0][1], normed)
        hits = [o for o, _ in normed if polarity(o) is pol]
        if len(hits) == 1:
            return _Choice(True, hits[0], normed)  # e.g. "No" -> "I have NEVER been employed by ASM"
        # several answers say yes: the words after the yes decide ("Yes, for any employer"
        # -> "I am authorized to work in this country for any employer", not "...for my
        # current employer")
        detail = set(want.split()) - _FILLER
        if len(hits) > 1 and detail:
            scores = sorted(((len(detail & set(norm(o).split())), o) for o in hits), key=lambda x: -x[0])
            if scores[0][0] > scores[1][0]:
                return _Choice(True, scores[0][1], normed)
        if len(hits) > 1 and len(want.split()) == 1:
            # a bare "Yes" among "Yes, for any employer" / "Yes, for my current employer only": the person says
            return _Choice(True, None, normed)
        # e.g. "No, I will not require sponsorship" vs "No" — fall through to overlap
    return _Choice(False, None, normed)


# Words that make a choice more than its level's bare name ("Bachelor of Applied Science", "with Honors", "equivalent
# experience"); "or equivalent" and "4-year college" add nothing
_MORE_THAN_BARE = re.compile(r"\bapplied\b|\bhonou?rs\b|\bequivalent (?:work )?experience\b|"
                             r"\b(?:bachelor|master|associate)s?(?: s)?(?: degree)? of (?!college\b)\w+")


_LEVEL_OR_KIND = re.compile(r"\W*(?:associate|bachelor|master)['\u2019]?s?['\u2019]?(?: degree)?\s*/\s*\w", re.I)


def _another_kind(said: str, option: str, kind: str) -> bool:
    """Is this the only choice of the level, and one of another kind than the answer's (a Bachelor of Arts, or of
    Applied Science, for a Bachelor of Science)? `option`: norm()'s of `said`. A level with some of its kinds beside it
    ("Bachelor's Degree (BA, BS)", "Masters/MBA") is the level."""
    kinds = _degree_kinds(option)
    if not re.search(r"\bhonou?rs\b", option) and (
            len(kinds) > 1 and _DEGREE_LIST.search(said) or _LEVEL_OR_KIND.match(said)):
        return False
    return kind not in kinds and bool(kinds or _MORE_THAN_BARE.search(option))


def _degree_choice(want: str, normed: list[tuple[str, str]], major: str = "") -> _Choice:
    """For a degree: the choice of its level (and of its kind, where the list has several), or the choices narrowed
    to that level. Never a choice in a field that is neither the answer's nor the major's."""
    dk = degree_key(want)
    if dk:
        listed = normed
        normed = [(o, n) for o, n in normed if not _names_another_field(o, want, major)]
        same = [(o, n) for o, n in normed if degree_key(n) == dk and _same_schooling(want, n)]
        if not same and any(degree_key(n) for _, n in listed):
            # a level the list lacks is never another level, nor a GED a diploma ("Bachelor's Degree" among Master's,
            # Doctorate and Other was Master's, by the words they share: the review of Oct 15): the person's to say
            return _Choice(True, None, normed)
        kind = degree_kind(want)
        if len(same) == 1:
            return _Choice(True, None if kind and _another_kind(*same[0], kind) else same[0][0], normed)
        # several of that level ("Bachelor of Arts", "Bachelor of Science"): the kind the answer names, however
        # each writes it ("Bachelor of Science" is "BS", "B.S." or "Bachelor's - BS"); none named, none picked
        if kind and len(same) > 1:
            of_kind = [o for o, n in same if degree_kind(n) == kind]
            if len(of_kind) == 1:
                return _Choice(True, of_kind[0], normed)
        if kind and len(same) > 1 and not any(degree_kind(n) == kind for _, n in same):
            # none of the kind the answer names ("Bachelor of Science" among an Arts one and the bare level): the bare
            # level where the list has it, else the person's to say, never the other kind
            bare = [o for o, n in same if degree_kind(n) is None and not _MORE_THAN_BARE.search(n)]
            if not bare:
                return _Choice(True, None, normed)
            return _Choice(True, next((o for o in bare if "degree" in norm(o).split()), bare[0]), normed)
        if not kind and len({degree_kind(n) for _, n in same} - {None}) > 1:
            # a bare "Bachelor's Degree" among "Bachelor's - BS" and "Bachelor's - BA": the person's to say
            return _Choice(True, None, normed)
        if len(same) > 1 and all(degree_kind(n) is None for _, n in same):
            # the level written twice, no kind named in either (ASM's "Bachelors" and "Bachelor's Degree", the second
            # nightly at every employer, Oct 12): the same answer, so the one that says it's a degree, else the first
            return _Choice(True, next((o for o, n in same if "degree" in n.split()), same[0][0]), normed)
        if same:
            normed = same
    return _Choice(False, None, normed)


def _containment_choice(want: str, wanted: set[str], normed: list[tuple[str, str]]) -> tuple[str | None, list[str]]:
    """The one choice that contains the answer, else the one the answer contains (whole words), or None; and the
    choices that contain it (the one whose extra words the answer's aliases, `wanted`, explain first, else the one with
    the fewest)."""
    contains = [o for o, n in normed if want and within_words(want, n)]
    if len(contains) == 1:
        return contains[0], contains
    if len(contains) > 1:
        # "United States" in both "...of America" and "...Minor Outlying Islands": take the
        # one whose extra words the aliases explain, else the one with the fewest extra words
        known = {t for a in wanted for t in a.split()}
        def extra(o: str) -> int:
            return len(set(_strip_codes(norm(o)).split()) - set(want.split()) - known)
        contains.sort(key=extra)
    # whole words only: "male" is in "female", "no" in "not"
    contained = [o for o, n in normed if n and within_words(n, want)]
    if len(contained) == 1:
        return contained[0], contains
    return None, contains


def _overlap_choice(want: str, normed: list[tuple[str, str]], pol: bool | None, contains: list[str]) -> str | None:
    """The choice that shares the most words with the answer (half of all theirs at least), never one that says the
    opposite yes or no (`pol`); else the first that contains the answer (`contains`); else None."""
    wt = set(want.split())
    best, best_score = None, 0.0
    for o, n in normed:
        ot = set(n.split())
        if not ot or not wt:
            continue
        score = len(wt & ot) / len(wt | ot)
        if pol is not None and polarity(o) is not None and polarity(o) is not pol:
            continue
        if score > best_score:
            best, best_score = o, score
    if best_score >= 0.5:
        return best
    if contains:
        return contains[0]
    return None


@dataclass
class Answer:
    value: Any
    rule: str


Getter = Callable[[Profile, dict], Any]


def _p(path: str) -> Getter:
    return lambda prof, job: prof.get(path)


def _eeo_gender(prof: Profile, job: dict) -> Any:
    """The profile's gender, its one-letter forms spelled out ("M" is "Male")."""
    value = prof.get("eeo.gender")
    return {"m": "Male", "f": "Female"}.get(norm(value), value) if isinstance(value, str) else value


def _eeo_disability(prof: Profile, job: dict) -> Any:
    """The profile's disability answer, "None" read as no disability."""
    value = prof.get("eeo.disability")
    return "No" if isinstance(value, str) and norm(value) in ("none", "no disabilities") else value


def _city_state(prof: Profile, job: dict) -> Any:
    """"Where are you currently located?": the address's city and state ("Chandler, AZ")."""
    city, state = prof.get("personal.address.city"), prof.get("personal.address.state")
    return f"{city}, {state}" if city and state else None


def _yn(path: str, invert: bool = False) -> Getter:
    def g(prof: Profile, job: dict) -> Any:
        v = prof.get(path)
        if isinstance(v, bool):
            return "Yes" if v != invert else "No"
        return None if invert else v  # free text can't be turned around

    return g


_US_CITIZENSHIP = re.compile(r"(the )?(united states( of america)?|u ?s( ?a)?|american?)")
# The U.S. citizen question as the label writes it, and what follows it
_US_WRITTEN = r"(?:u\.?\s?s\.?(?:\s?a\.?)?|united\s+states(?:\s+of\s+america)?)"
_ARE_YOU = r"\bare\s+you\s+(?:currently\s+|presently\s+|now\s+)?an?\s+"  # ("Are you currently a ...": the ninth review)
_CITIZEN_ASKED = re.compile(rf"{_ARE_YOU}(?:{_US_WRITTEN}[\s-]*)?citizen(?:\s+of\s+the\s+{_US_WRITTEN})?"
                            r"(?P<rest>.*)$", re.I | re.S)
# ...the same question in other words: "or not", "or (a U.S.) national"
_SAME_QUESTION = re.compile(rf"\s*,?\s*\(?\s*or\s+(?:not|(?:an?\s+)?(?:{_US_WRITTEN}\s+)?national)\b\s*\)?", re.I)
# ...and the answers it takes, written after it: "Are you a US citizen: Yes/No", "..., yes or no?"
_YES_NO_TAIL = re.compile(r"\s*[:,\-\u2013]?\s*\(?\s*yes\s*(?:/|or)\s*no\b\)?", re.I)
# ...and around it, only what's on this list (the reviews of Oct 18): before it a numbering or a heading of its own
# ("3)", "Q3:", "Citizenship:", "U.S. Citizenship -"); after it its end, the answers it takes, and a few sentences that
# say no more than it ("This position requires US citizenship.", "Proof of citizenship will be required.", "Please
# select Yes or No."). Anything else beside it may change what its Yes or No would say ("Select Yes if currently
# employed by Acme.", "Must hold an active Secret.", "Willing to relocate (Y/N)"): left, never guessed at
_NUMBERING = r"(?:\(?\s*(?:q\s*)?\d+[a-z]?\s*[.):\]]|[a-z][.)]|#\s*\d+[.):]?)"
_OWN_HEADING = re.compile(rf"^\s*{_NUMBERING}?\s*(?:(?:(?:u\.?\s?s\.?\s*|united states\s+)?citizenship(?:\s+status)?|"
                          r"(?:u\.?\s?s\.?\s*|united states\s+)person(?:\s+status)?|export\s+controls?|"
                          r"required|eligibility|(?:work|employment)\s+eligibility|"
                          r"work authori[sz]ation(?:\s+status)?)\s*(?::|\s[-\u2013\u2014]))?\s*$", re.I)
_US_SAID = r"(?:u\.?\s?s\.?(?:\s?a\.?)?\s+|united states\s+)?"
# (and the employer's word that it won't sponsor, alone in its sentence: "Note: this position is not eligible for visa
# sponsorship.", "We are unable to sponsor visas for this role.", "No sponsorship is available.": the seventh review of
# Oct 18, which found such a note read out of the label before the check, with an instruction in it)
_SPONSORSHIP = r"(?:(?:visa|employment|immigration|work\s+visa|h-?1\s?b)\s+)?sponsorship"
_NEGATED = (r"(?:does\s+not|doesn[\u2019']?t|do\s+not|don[\u2019']?t|cannot|can\s+not|can[\u2019']?t|will\s+not|"
            r"won[\u2019']?t|is\s+not|isn[\u2019']?t|are\s+not|aren[\u2019']?t)")
_NO_SPONSORSHIP_SAID = (
    r"(?:(?:please\s+)?note\s*[:,\-\u2013]?\s*)?"
    r"(?:(?:we|this\s+(?:position|role|job|opportunity)|the\s+(?:company|employer|position|role))\s+"
    rf"(?:(?:is|are)\s+(?:not\s+eligible\s+for|unable\s+to\s+(?:offer|provide))\s+{_SPONSORSHIP}|"
    rf"{_NEGATED}\s+(?:able\s+to\s+)?(?:offer|provide|support)\s+{_SPONSORSHIP}|"
    rf"(?:(?:is|are)\s+unable\s+to|{_NEGATED}(?:\s+able\s+to)?)\s+sponsor(?:\s+(?:work\s+|employment\s+)?visas)?)|"
    rf"no\s+{_SPONSORSHIP}\s+is\s+(?:available|offered|provided)|"
    rf"{_SPONSORSHIP}\s+is\s+not\s+(?:available|offered|provided))"
    r"(?:\s+for\s+this\s+(?:position|role|job|opportunity))?")
_SAYS_NO_MORE = re.compile(
    rf"^(?:(?:this|the)\s+(?:position|role|job)\s+requires\s+{_US_SAID}citizenship|"
    rf"{_US_SAID}citizenship\s+is\s+(?:required|a\s+requirement)(?:\s+for\s+this\s+(?:position|role|job))?|"
    rf"proof\s+of\s+{_US_SAID}citizenship\s+(?:will\s+be|is|may\s+be)\s+(?:required|a\s+requirement)"
    r"(?:\s+(?:at|upon)\s+hire|\s+for\s+this\s+(?:position|role|job))?|"
    r"(?:please\s+)?(?:select|choose|answer|check|mark)\s+(?:one|yes\s+or\s+no|yes\s*/\s*no)|"
    rf"\(?\s*(?:yes\s*/\s*no|y\s*/\s*n)\s*\)?|\[\s*yes\s*/\s*no\s*\]|{_NO_SPONSORSHIP_SAID}|"
    r"(?:this|the)\s+(?:position|role|job)\s+requires\s+access\s+to\s+export[-\s]controlled\s+(?:information|"
    r"technology|technical\s+data|data|items))\W*$", re.I)
# (as the normalized rules read it: "or ..." or "by ..." after "citizen", but "or not" and "or (a U.S.) national")
_CITIZEN_GOES_ON = r"(?! (?:by\b|or\b(?! (?:not|(?:an? )?(?:u ?s )?national)\b)))"


# Qorvo's note inside the definition's brackets, which says no more to a U.S. citizen (a refugee, a U.S. person, may
# have such an application pending: read out for no one else)
_NOT_FOR_A_CITIZEN = re.compile(
    r"[.\s]*Note:\s*Select\s+No\s+if\s+you\s+hold\s+a\s+temporary\s+visa\s+status\s+or\s+have\s+a\s+pending\s+"
    r"application\s+for\s+(?:lawful\s+)?permanent\s+residence,?\s+or\s+asylum\s+status\.?\s*(?=\)\s*\*?\s*$)", re.I)


def _asks_more_than_citizenship(raw_label: str, persons: bool = False) -> bool:
    """Whether the label holds anything beside "Are you a U.S. citizen" that isn't on the short list of what says no
    more (_OWN_HEADING before it; after it its end, the answers it takes, "or not", "(or a US national)", and
    _SAYS_NO_MORE's sentences). Anything else, a question, a condition, a request or another requirement ("Select Yes
    if currently employed by Acme.", "This role requires an active TS/SCI.", "Do you hold a valid work visa? Are you a
    US citizen?"), may change what its Yes or No would say: left for the person, never guessed at (the reviews of
    Oct 18). A citizen question the check can't place is left where the label asks anything else. With `persons`, the
    U.S. person's question, held to the same list: "Are you a U.S. person", or the citizen question with the others
    named after it (_PERSONS_AFTER), and nothing more ("...or permanent resident and able to obtain a clearance?",
    "Are you a U.S. citizen (permanent residents do not qualify)?": the eighth review of Oct 18)."""
    text = re.sub(r"\s+", " ", re.sub(r"\(required\)|\*", " ", raw_label or "", flags=re.I)).strip()
    m = citizen = _CITIZEN_ASKED.search(text)
    if persons and m is None:
        m = _US_PERSON_ASKED.search(text)
        if m is None and (m := _BARE_ASKED.search(text)) is not None and m.group("citizen"):
            citizen = m
    if m is None:
        return text.count("?") > 1 or bool(re.search(r"\b(are|do|can|will|have)\s+you\b", text, re.I))
    if not _OWN_HEADING.match(text[:m.start()]):
        return True
    rest = m.group("rest")
    if persons:
        rest = _undotted(rest)
        named = (_PERSONS_AFTER if citizen else _PERSON_DEFINED).match(rest)
        if citizen and named is None:
            return True  # (the citizen's question alone: never the U.S. person's to answer)
        rest = rest[named.end():] if named else rest
    else:
        same = _SAME_QUESTION.match(rest)
        rest = rest[same.end():] if same else rest
    told = _YES_NO_TAIL.match(rest)
    rest = rest[told.end():] if told else rest
    rest = re.sub(r"^\s*[?!.;]", "", rest)
    rest = _undotted(rest)
    if persons and (said := _PERSON_DEFINED.match(rest)):
        # (its persons or its definition after its "?": "Are you a U.S. Person? (U.S. citizen, ...)")
        rest = rest[said.end():]
    # (a sentence in brackets is read as itself: "(This position requires U.S. citizenship.)")
    return any(not _SAYS_NO_MORE.match(said.strip().lstrip("([").strip())
               for said in re.findall(r"[^.?!;]+[.?!;]*", rest) if re.search(r"\w", said))


def _undotted(text: str) -> str:
    """("U.S." ends no sentence)"""
    return re.sub(r"\b(?:[A-Za-z]\.){2,}", lambda a: a.group(0).replace(".", ""), text)


# The U.S. person's question, which starts as the citizen's and goes on to the others in its first sentence, unnegated
# (export control's "Are you a U.S. citizen or permanent resident?", "..., national, lawful permanent resident, refugee
# or asylee?"); never "Are you a US citizen (do not include permanent residents)?"
_OTHER_US_PERSONS = re.compile(r"\b(?:lawful\s+permanent|permanent\s+residen\w*|green\s+card|refugee|asyl\w*|"
                               r"protected\s+individual|us\s+person)", re.I)
_NOT_THEM = re.compile(r"\b(?:not|n[\u2019']t|excluding|exclud\w*|except|other\s+than|without)\b(?:\W+\w+){0,4}?\W+"
                       r"(?:lawful\s+)?(?:permanent|green\s+card|refugee|asyl)", re.I)


# ...as it names them, once "U.S." has lost its dots: "..., national, lawful permanent resident, refugee or asylee",
# "...or green card holder (as defined by 8 U.S.C. 1324b(a)(3))"; and "Are you a U.S. person", with the same said of it
_PERSON_NAMED = (r"(?:an?\s+)?(?:other\s+)?(?:us\s+|usa\s+|united\s+states\s+)?(?:citizen|national|(?:lawful\s+|"
                 r"legal\s+)?permanent\s+residen(?:t|ce)(?:\s+alien)?|green\s+card(?:\s+holder)?|refugee|(?:political\s+)?asylee|"
                 r"(?:person\s+)?granted\s+asylum|protected\s+individual|person)s?"
                 r"(?:\s+of\s+the\s+(?:us|usa|united\s+states(?:\s+of\s+america)?))?")
_CITE = (r"(?:8\s+usc\s*(?:\u00a7\s*)?1324b(?:\s*\(\w+\))*|22\s+cfr\s*(?:\u00a7\s*)?120(?:\.\d+)*|"
         r"15\s+cfr\s*(?:\u00a7\s*)?772(?:\.\d+)*)")
_RULES_NAMED = (r"(?:(?:the\s+)?(?:itar|ear)(?:\s*/\s*(?:itar|ear))?|(?:the\s+)?(?:us\s+)?(?:export\s+control|export\s+"
                r"administration|international\s+traffic\s+in\s+arms)\s+(?:laws?(?:\s+and\s+regulations?)?|"
                rf"regulations?)(?:\s*\((?:ear|itar)\))?|{_CITE})")
_DEFINITION = (rf"(?:as\s+(?:that\s+term\s+is\s+)?defined\s+(?:by|in|under)|under)\s+{_RULES_NAMED}(?:\s*(?:and|or|"
               rf"/)\s*{_RULES_NAMED})?(?:\s*\(\s*{_CITE}\s*\))?")
# ("green card" holder), in brackets of its own right after a person's name, its quotes (around either, or both words)
# or none, and "i.e." before it
_GREEN_CARD = (r"(?:\s*\(\s*(?:ie,?\s+)?[\"'\u2018\u201c\u201d]?green\s+card[\"'\u2019\u201c\u201d]?\s+"
               r"holder[\"'\u2019\u201c\u201d]?\s*\))?")
_PERSON_ITEM = rf"{_PERSON_NAMED}{_GREEN_CARD}(?:\s*,?\s*{_DEFINITION})?"
_JOINED = r"(?:\s*,\s*(?:or\s+|and/or\s+)?|\s*/\s*|\s+(?:or|and/or)\s+)"
# (its definition may open "A U.S. person is ...", or, where it names them all, "which is defined as ...": Arizona
# Public Service's)
_PERSONS_IN_BRACKETS = (rf"\s*\(\s*(?:(?:an?\s+)?us\s+person\s+(?:is|means)\s+|(?:which\s+is\s+)?defined\s+as\s+"
                        rf"(?=.*\bcitizen)(?=.*\bpermanent\s+residen)(?=.*\basylee)(?=.*\brefugee))?"
                        rf"(?:{_PERSON_ITEM}(?!{_JOINED})|(?=[^)]*\bcitizen){_PERSON_ITEM}(?:{_JOINED}{_PERSON_ITEM})+|"
                        rf"{_DEFINITION})\s*\.?\s*\)")
# (after "U.S. citizen or", the citizens are named already: a bracket of the others alone is right)
_PERSONS_LISTED = rf"\s*\(\s*{_PERSON_ITEM}(?:{_JOINED}{_PERSON_ITEM})+\s*\.?\s*\)"
_PERSONS_AFTER = re.compile(rf"(?:{_JOINED}{_PERSON_ITEM}(?:{_PERSONS_IN_BRACKETS}|{_PERSONS_LISTED})?)+"
                            rf"(?:\s*,?\s*{_DEFINITION})?", re.I)
_PERSON_DEFINED = re.compile(rf"(?:{_PERSONS_IN_BRACKETS}|\s*,?\s*{_DEFINITION}){{0,2}}", re.I)
_QUOTED = "[\"'\u201c\u201d\u2018\u2019]?"
_US_PERSON_ASKED = re.compile(rf"{_ARE_YOU}{_QUOTED}{_US_WRITTEN}[\s-]*person\b{_QUOTED}(?P<rest>.*)$", re.I | re.S)
# ...and either as a bare label, alone or after its own heading or numbering ("U.S. Citizen or Permanent Resident",
# "Export Control: U.S. Person"; the ninth review: one the check didn't know was answered with
# nothing checked around it)
_BARE_ASKED = re.compile(rf"(?:^|(?<=[:.)\]?])|(?<=\s[-\u2013\u2014]))\s*(?:(?:{_US_WRITTEN}\s+)?(?P<citizen>citizen)"
                         rf"\b|{_QUOTED}{_US_WRITTEN}[\s-]*person\b{_QUOTED})(?P<rest>.*)$", re.I | re.S)
# A list of the persons that names those a permanent resident is among, or the U.S. person by name: otherwise ("Are you
# a U.S. citizen or refugee/asylee?") the profile's us_person says nothing of them (_among_the_named)
_NAMES_RESIDENTS = re.compile(r"permanent\s+residen|green\s+card|\bus\s+person\b", re.I)
# ...after another question, or a short phrase before a colon or a dash: never answered as one (_OWN_HEADING's are)
_ANOTHER_HEAD = re.compile(r"\?\s*$|^[^?:]{1,60}(?::|\s[-\u2013\u2014])\s*$")
# Which rules read each question (_citizen_question)
_ASKED_BY = {"us_citizen": {"us_citizen", "citizenship", "citizen_or_authorized"},
             "us_person": {"us_person", "us_person_listed", "citizen_or_authorized"}}


def _citizen_question(raw_label: str) -> str:
    """Which U.S. question the label asks: "us_citizen" for "Are you a U.S. citizen", "us_person" for the U.S. person's
    ("Are you a U.S. person", or the citizen question going on to the others in its first sentence, unnegated), "" for
    neither. Only that question's own rules read the label (_ASKED_BY), held to the short list of what says no more
    (_asks_more_than_citizenship), never another work rule's reading of what's around it ("Are you a US citizen? Will
    you require visa sponsorship?" is no sponsorship question for a citizen's No, nor "Work Authorization: Are you a US
    citizen?" an authorized person's Yes: the seventh and eighth reviews of Oct 18)."""
    text = re.sub(r"\s+", " ", raw_label or "")
    m = _CITIZEN_ASKED.search(text)
    if m is None:
        if _US_PERSON_ASKED.search(text):
            return "us_person"
        bare = _BARE_ASKED.search(text)
        # (or after another question, or a short phrase of its own: "Legally authorized to work? U.S. citizen?",
        # "Authorized to work in the US: U.S. citizen?" are the citizen's too, never one Yes for both; left, as no
        # heading of the question's own is before it: the eleventh review of Oct 18)
        if bare is None or not (_OWN_HEADING.match(text[:bare.start()]) or _ANOTHER_HEAD.search(text[:bare.start()])):
            return ""
        # (a bare "U.S. Citizen?" after "Work Authorization:" is the citizen's, never the work authorization rule's
        # Yes: the tenth review of Oct 18)
        return "us_citizen" if bare.group("citizen") and not _PERSONS_AFTER.match(_undotted(bare.group("rest"))) \
            else "us_person"
    first = re.split(r"[?.!;]", _undotted(m.group("rest")), maxsplit=1)[0]
    return "us_person" if _OTHER_US_PERSONS.search(first) and not _NOT_THEM.search(first) else "us_citizen"


def _from_the_question(raw_label: str) -> str:
    """The label from the U.S. citizen's or person's question on, without its heading ("U.S. Person: Are you a U.S.
    citizen, refugee or asylee?" names no permanent residents: the tenth review of Oct 18)."""
    text = re.sub(r"\s+", " ", raw_label or "")
    for asked in (_CITIZEN_ASKED, _US_PERSON_ASKED):
        if (m := asked.search(text)) is not None:
            return text[m.start():]
    bare = _BARE_ASKED.search(text)
    return text[bare.start():] if bare is not None and _OWN_HEADING.match(text[:bare.start()]) else text


def _among_the_named(prof: Profile, job: dict) -> Any:
    """The U.S. person's question naming only some of them, never the permanent residents ("Are you a U.S. citizen,
    national, refugee or asylee?"): a citizen's Yes, and No for one who is no U.S. person at all; a permanent resident's
    is left (the ninth review of Oct 18: their us_person said Yes)."""
    if prof.get("work_authorization.us_citizen") is True:
        return "Yes"
    return "No" if prof.get("work_authorization.us_person") is False else None


# Infineon's list of the persons (the run of Dec 27), the whole question as norm() writes it: its last, a temporary
# resident, the profile doesn't hold
_US_PERSONS_LISTED = (
    r"^are you one of the following (?:a )?citizen or national of the united states lawful permanent resident refugee "
    r"asylee or temporary resident does not include nonimmigrant visas such as (?:(?:[a-z] \d[a-z]?|etc) ?)+$")


def _one_of_the_persons(prof: Profile, job: dict) -> Any:
    """Yes for a U.S. citizen or a U.S. person; never No: a temporary resident is among them, whom the profile's "not a
    U.S. person" doesn't rule out."""
    facts = (prof.get("work_authorization.us_person"), prof.get("work_authorization.us_citizen"))
    return "Yes" if True in facts else None


def _us_citizen(prof: Profile, job: dict) -> Any:
    """Whether the person is a U.S. citizen: the profile's us_citizen, or where it doesn't say, a citizenship that is
    the United States. Another country's citizenship says nothing of a second, U.S. one: left."""
    said = _yn("work_authorization.us_citizen")(prof, job)
    if said is not None:
        return said
    return "Yes" if _US_CITIZENSHIP.fullmatch(norm(prof.get("work_authorization.citizenship"))) else None


# A choice that is a citizen's status, and nothing more: "Citizen", "U.S. Citizen", "Citizen of the United States",
# "Citizen or National of the United States" (a citizen is one)
_CITIZEN_LEAF = re.compile(r"(?:(?P<before>[a-z ]+?) )?citizen(?: or (?:an? )?national)?"
                           r"(?: of (?:the )?(?P<after>[a-z ]+))?")
# A choice that names a status, not a country alone ("Permanent Resident of the United States", "Work Visa")
_A_STATUS = re.compile(r"\b(citizen\w*|nationals?|nationality|residents?|residence|residency|visas?|permits?|"
                       r"green card|refugee|asylee|asylum|status|immigra\w*|alien|non|naturali[sz]\w*)\b")


def _citizen_leaf(option: str, country: str) -> bool:
    """Is this choice a citizen's status, of `country` where it names one ("Citizen", "U.S. Citizen" of the United
    States; never "Non-Citizen", "Dual Citizen" or another country's)?"""
    m = _CITIZEN_LEAF.fullmatch(norm(option))
    if m is None or m.group("before") and m.group("after"):
        return False
    named = m.group("before") or m.group("after")
    return not named or same_country(named, country)


def names_a_status(choice: Any) -> bool:
    """Does a list's choice name a status (a citizen's, a resident's, a visa), not a place alone?"""
    return bool(_A_STATUS.search(norm(choice)))


# A citizenship status's question (U.S. Bank's Workday "Citizenship Status", the live check of Nov 13: the country
# applied in, then the person's status there)
_STATUS_OF_CITIZENSHIP = re.compile(r"\bcitizenship status(es)?\b|\bstatus of (your )?citizenship\b|"
                                    r"\b(citizenship|citizen|immigration|residency|legal) status\b|"
                                    r"\bimmigration visa status\b")
# (a yes-or-no question that only has such words in it asks something else: "Do you have legal status to work in the
# US?", "Do you require a change in immigration status to work?": answered and remembered as any other)
_YES_NO_OPENING = re.compile(r"^(do|does|did|are|is|have|has|will|would|can|could|should|may)\b")


def asks_citizenship_status(label: Any) -> bool:
    """Does this question ask the person's citizenship status ("Citizenship Status*")? Its answer is the person's
    alone, for that list: never picked by a country's words inside a group (the fill's group_only), never remembered
    for another list (Desk.answer), never another list's remembered answer (resolve_field)."""
    said = norm(clean_label(str(label or "")))
    return bool(_STATUS_OF_CITIZENSHIP.search(said)) and not _YES_NO_OPENING.match(said)


# A getter's word that the question, though its words matched, isn't its own: the next rule's (_rule_answer)
_NOT_ASKED = object()
# "Can you provide proof of U.S. citizenship?", as written once "U.S." has lost its dots (_undotted): if hired, or able
# to, provide (furnish, present ...) proof (documentation, evidence ...) of (U.S.) citizenship, and nothing more
_PROOF_ASKED = re.compile(
    r"(?:(?:if|once|when)\s+(?:you\s+are\s+)?(?:hired|selected)\s*,?\s*|upon\s+hire\s*,?\s*)?"
    r"(?:(?:can|could|will|would)\s+you(?:\s+be\s+able\s+to)?|are\s+you\s+able\s+to)\s+"
    r"(?:provide|furnish|present|submit|produce|show)\s+(?:the\s+)?(?:proof|documentation|documents?|evidence|"
    rf"verification)\s+(?:of|showing|proving|for)\s+(?:your\s+)?(?P<us>{_US_WRITTEN}\s+)?citizenship"
    r"(?:\s*,?\s*(?:if|once|when|upon)\s+(?:you\s+are\s+)?(?:hired|selected|hire))?\s*\??", re.I)


def _proof_of_citizenship_asked(raw_label: str) -> str | None:
    """Which proof of citizenship the label asks for, and nothing more: "us" for the United States' ("Can you provide
    proof of U.S. citizenship?"), "any" for one it doesn't name ("...proof of citizenship?"), None where it asks
    anything else. Beside it, as beside "Are you a U.S. citizen" (_asks_more_than_citizenship), only its numbering or
    its own heading, the answers it takes and sentences that say no more (_SAYS_NO_MORE: NNSS's "2. Proof of U.S.
    Citizenship is a requirement for this position. Can you provide proof of U.S. Citizenship?", run 148)."""
    text = re.sub(r"\s+", " ", re.sub(r"\(required\)|\*", " ", raw_label or "", flags=re.I)).strip()
    text = re.sub(rf"^{_NUMBERING}\s*", "", _undotted(text), flags=re.I)
    asked = None
    for said in re.findall(r"[^.?!;]+[.?!;]*", text):
        said = said.strip()
        m = _PROOF_ASKED.search(said)
        if asked is None and m and _OWN_HEADING.match(said[:m.start()]) and not said[m.end():].strip():
            asked = "us" if m.group("us") else "any"
        elif re.search(r"\w", said) and not _SAYS_NO_MORE.match(said.lstrip("([").strip()):
            return None
    return asked


def _citizenship_proof(prof: Profile, job: dict, label: str = "") -> Any:
    """"Can you provide proof of U.S. citizenship?": a U.S. citizen can (Yes), one who isn't can't (No), as the
    profile says (_us_citizen; the owner's call, Oct 21: what the profile supports is answered). A citizenship the
    question doesn't name is a citizen's Yes only: another country's can be proved too. One that asks more is the next
    rule's (_NOT_ASKED)."""
    asked = _proof_of_citizenship_asked(label)
    if asked is None:
        return _NOT_ASKED
    said = _us_citizen(prof, job)
    return said if asked == "us" or said == "Yes" else None


_IF_HIRED = r"(?: (?:upon|if|once|when) (?:you are )?(?:hired|hire))?"


def _work_proof(prof: Profile, job: dict, label: str = "") -> Any:
    """The I-9's "Can you provide proof of eligibility to work?": the profile's authorized_to_work. Where it asks for
    proof of citizenship and the authorization ("...proof of U.S. citizenship and authorization to work?"), a citizen's
    Yes only (a permanent resident is authorized, but no citizen: the review of 0.3.227); "...citizenship or
    eligibility to work?", the authorization itself its other choice, stays the authorization's (never "...citizenship
    or permanent residency and authorization to work?": the second review's)."""
    asked = norm(label)
    either = (r"(?:(?:your |the )?(?:eligibility|authori[sz]ation|right) to (?:legally |lawfully )?work|(?:your |the )?"
              r"(?:employment|work) (?:eligibility|authori[sz]ation))")
    if re.search(r"\bcitizenship\b", asked) \
            and not re.search(rf"\bcitizenship or {either}(?: in the (?:u s|us|united states))?{_IF_HIRED}$|\b{either} "
                              rf"or (?:(?:u s|us|united states) )?citizenship{_IF_HIRED}$", asked):
        return "Yes" if _us_citizen(prof, job) == "Yes" else None
    return _yn("work_authorization.authorized_to_work")(prof, job)


# A security clearance the profile says the person holds now (work_authorization.security_clearance, "Secret (active)"
# as the template writes it): a level named (the DOE's Q and L too), and nothing that says it isn't held now or isn't
# one ("Secret (expired)", "TS, inactive", "eligible for a Secret", "Public Trust"); none where it says so ("None",
# "No", false)
_CLEARANCE_NONE = re.compile(r"^(?:none|no|n a|na|nil|not applicable|never)\b")
_CLEARANCE_NOT_NOW = re.compile(r"\b(?:not|inactive|expired|lapsed|former\w*|previous\w*|past|prior|once|terminated|"
                                r"revoked|denied|suspended|pending|process\w*|applied|applying|interim|eligib\w*|"
                                r"obtain\w*|reinstat\w*|held|had|was|until|before|sponsor\w*|public trust)\b")
# The DOE's Q and L as a question names them (a lone letter is no level there: "Q. Do you hold ...", "Q3"): "DOE Q",
# "an L clearance", "Q or L"
_DOE_ASKED = re.compile(r"\bdoe ([ql])\b|\b([ql])(?: level)?(?: or (?:higher|above))? (?:security )?clearance\b|"
                        r"\b([ql]) or ([ql])\b")
# ...and the levels a "Do you hold ... clearance?" names (on norm()'s text), with "or higher"
_LEVEL_NAMED = r"(?:top secret|secret|confidential|ts|sci|q|l)"
_LEVELS_NAMED = rf"{_LEVEL_NAMED}(?:(?: or | and | ){_LEVEL_NAMED})*"
_OR_HIGHER = r"(?: or (?:higher|above|greater|better))"


def _clearance_levels(text: str, asked: bool = False) -> set[tuple[str, int, bool]]:
    """The clearance levels a text names (norm()'s), each as (scale, rank, SCI): the national security scale's Top
    Secret (TS) over Secret over Confidential ("nsi", the DoD's and other agencies'), with SCI (which only a Top Secret
    has); the DOE's Q over L ("doe"). `asked`: a question's words, whose lone Q or L is a level only beside "clearance"
    or "DOE" (_DOE_ASKED)."""
    found: set[tuple[str, int, bool]] = set()
    if re.search(r"\bsci\b", text):
        found.add(("nsi", 3, True))
    elif re.search(r"\b(?:ts|top secret)\b", text):
        found.add(("nsi", 3, False))
    if re.search(r"(?<!top )\bsecret\b", text):
        found.add(("nsi", 2, False))
    if re.search(r"\bconfidential\b", text):
        found.add(("nsi", 1, False))
    letters = [g for m in _DOE_ASKED.finditer(text) for g in m.groups() if g] if asked \
        else re.findall(r"\b([ql])\b", text)
    found |= {("doe", 2 if g == "q" else 1, False) for g in letters}
    return found


# The agency a clearance is the DoD's or the DOE's by (on norm()'s text), and one that's another agency's
_DOD_NAMED = re.compile(r"\b(?:dod|department of defense|defense department|army|navy|air force|marine corps|marines|"
                        r"space force|dcsa|dss|disa)\b")
_DOE_NAMED = re.compile(r"\b(?:doe|department of energy|energy department|nnsa)\b")
_OTHER_AGENCY = re.compile(r"\b(?:dhs|homeland security|department of state|state department|doj|department of justice|"
                           r"fbi|cia|odni|nasa|nrc|nuclear regulatory|treasury|opm|faa|tsa|hhs|coast guard|uscg)\b")
# ...and a clearance that isn't the U.S. Government's at all
_FOREIGN_CLEARANCE = re.compile(r"\b(?:foreign|nato|canad\w*|british|u k|australian?|german|french|israeli|european|"
                                r"five eyes)\b")


def _clearance_not_now(said: str) -> bool:
    """Whether a clearance the profile writes out (norm()'s) may not be one the U.S. Government granted the person and
    they hold now: one it says isn't (_CLEARANCE_NOT_NOW: "Secret (expired 2021)", "Interim Secret", "Eligible for
    Secret"), one with a date and nothing saying it's active or current ("Secret (2012-2016)", "Secret 2016", "Secret
    (DoD), last investigated 2015"), or the years it ran, active or not ("Secret (active 2012-2016)", "Top Secret,
    active 2015-2019": the second review of 0.3.227), another country's or NATO's ("Canadian Secret (active)", "Secret
    (UK)")."""
    return bool(_CLEARANCE_NOT_NOW.search(said)
                or re.search(r"\b(?:19|20)\d\d\b", said) and not re.search(r"\b(?:active|current)\b", said)
                or re.search(r"\b(?:19|20)\d\d (?:to |through |thru |until )?(?:19|20)\d\d\b", said)
                or _FOREIGN_CLEARANCE.search(said) or _OTHER_COUNTRIES.search(said))


def _clearance_held(prof: Profile, job: dict, label: str = "") -> Any:
    """"Do you currently have a security clearance granted by the U.S. Government?" (NNSS's question 9, run 148): Yes
    where the profile names one held now (an "active" one where the question asks for that), No where it says none,
    else the person's. A question naming a level ("Do you hold an active Secret clearance or higher?", "...TS/SCI?") is
    Yes only for one the profile names that meets it (Top Secret meets Secret, Q meets L, and TS/SCI needs SCI named;
    "Secret and Q" both), never from a bare true: the person's. So is one naming the agency (the DoD's, the DOE's): a
    bare true doesn't say whose, and another agency's is none of its (a Q is the DOE's; a Secret is taken for the
    DoD's only where the profile names no agency at all, never the DOE's: "Secret (active), DOE" is none of the
    DoD's, the second review of 0.3.227)."""
    held = prof.get("work_authorization.security_clearance")
    asked_by = norm(label)
    asked = _clearance_levels(asked_by, asked=True)
    agencies = {name for name, named in (("dod", _DOD_NAMED), ("doe", _DOE_NAMED)) if named.search(asked_by)}
    if isinstance(held, bool):
        return "No" if not held else None if asked or agencies else "Yes"
    said = norm(held)
    if not said:
        return None
    if _CLEARANCE_NONE.match(said):
        return "No"
    has = _clearance_levels(said)
    if _clearance_not_now(said) or not has:
        return None
    if re.search(r"\bactive\b", asked_by) and not re.search(r"\bactive\b", said):
        return None  # ("Secret" may be one held but not active now)
    if asked:
        meets = [any(h[0] == a[0] and h[1] >= a[1] and (h[2] or not a[2]) for h in has) for a in asked]
        both = re.search(rf"\b{_LEVEL_NAMED} and {_LEVEL_NAMED}\b", asked_by)
        if not (all(meets) if both else any(meets)):
            return None  # (a lower one, another scale's, a Top Secret without its SCI named, one of two asked)
    if agencies:
        theirs = {"doe"} if _DOE_NAMED.search(said) or any(h[0] == "doe" for h in has) else set()
        if _DOD_NAMED.search(said) or not theirs and any(h[0] == "nsi" for h in has) \
                and not _OTHER_AGENCY.search(said):
            theirs.add("dod")
        if not agencies & theirs:
            return None  # (another agency's, or one whose agency the profile doesn't say)
    return "Yes"


def _clearance_said(prof: Profile, job: dict, label: str = "") -> Any:
    """The profile's security_clearance as written, for a box or list about the clearance (a level among levels); never
    a bare true or a yes for a question naming a level, which it doesn't say is met (_clearance_held), nor a clearance
    that may not be held now or may not be the U.S. Government's (_clearance_not_now: "Secret (expired 2021)" is no
    Secret held, for "What level of security clearance do you hold?")."""
    held = prof.get("work_authorization.security_clearance")
    if _clearance_levels(norm(label), asked=True) and (held is True or isinstance(held, str) and polarity(held)):
        return None
    if isinstance(held, str) and not _CLEARANCE_NONE.match(norm(held)) and _clearance_not_now(norm(held)):
        return None
    return held


def _authorized(prof: Profile, job: dict) -> Any:
    """Authorized and needing no sponsorship means authorized for any employer, which is
    what forms that also offer "for my current employer" (ASM) are asking."""
    if prof.get("work_authorization.authorized_to_work") is True and \
            prof.get("work_authorization.requires_sponsorship") is False:
        return "Yes, for any employer"
    return _yn("work_authorization.authorized_to_work")(prof, job)


def _edu(summary_key: str, entry_key: str) -> Getter:
    """education.<summary_key>, else the most recent education_history entry."""
    def g(prof: Profile, job: dict) -> Any:
        value = prof.get(f"education.{summary_key}")
        if value is None:
            entries = [e for e in _listed(prof.get("education_history")) if isinstance(e, dict)]
            value = entries[0].get(entry_key) if entries else None
        return value
    return g


def _full_name(prof: Profile, job: dict) -> str | None:
    return prof.full_name or None


def _preferred_full_name(prof: Profile, job: dict) -> str | None:
    first = prof.get("personal.preferred_name") or prof.get("personal.first_name")
    return " ".join(str(x).strip() for x in (first, prof.get("personal.last_name")) if x) or None


def _state(prof: Profile, job: dict) -> str | None:
    s = prof.get("personal.address.state")
    if s and str(s).upper() in US_STATES:
        return US_STATES[str(s).upper()]
    return s


def canonical_country(country: Any) -> str:
    n = norm(country)
    for group in _COUNTRY_ALIASES:
        if n in group:
            return max(group, key=len)
    return n


# A choice of a list of country codes: its dial code first or last, and a country's name (letters) or nothing
_CODE_CHOICE = re.compile(r"(?:\(?\+\s?\d{1,4}\)?[\s:-]*(?P<after>[^\d+]*)|"
                          r"(?P<before>[^\d+]*?)[\s:-]*\(?\+\s?\d{1,4}\)?)")
_PHONE_KIND = re.compile(r"\b(?:home|work|mobile|cell\w*|phone|fax|office|business|primary|other|pager|landline)\b",
                         re.I)


def _a_code_list(field: dict) -> bool:
    """A list of phones' country codes: on its "Country code" placeholder, or every choice a country's name with its
    code or a bare code ("Home +1" is neither), where any names a country at all one the desk knows."""
    options = [str(o) for o in field.get("options") or [] if not is_empty_value(o)]
    return bool(re.fullmatch(r"(?:country|dial(?:l?ing)?|calling) code", str(field.get("value") or "").strip(), re.I)) \
        or bool(options) and _codes_of_countries(options)


def _codes_of_countries(options: list[str]) -> bool:
    found = [_CODE_CHOICE.fullmatch(o.strip()) for o in options]
    names = [norm(m["after"] or m["before"] or "") for m in found if m]
    if len(names) < len(options) or any(_PHONE_KIND.search(n) for n in names):
        return False
    said = [n for n in names if len(n) > 2]  # ("+1 CA": a country's two letters)
    return not said or any(n in _US_NAMES or _OTHER_COUNTRIES.search(n) for n in said)


def _phone_code(prof: Profile, job: dict) -> str | None:
    # Workday-style pickers list "United States of America (+1)", "Canada (+1)", ...
    # Asked, never guessed: where the profile names no country and no code (or only a code several countries share),
    # or the saved phone's own "+44" isn't the code
    saved = str(prof.get("personal.phone_country_code") or "").strip()
    country = prof.get("personal.address.country", "")
    digits = re.sub(r"\D", "", saved or "+1")
    written = str(prof.get("personal.phone") or "").strip()
    if written.startswith("+") and not re.sub(r"\D", "", written).startswith(digits):
        return None
    # (a phone of another country's than the address: its code alone says which, "+52" in the United States)
    if not country or digits != "1" and norm(country) in {*_US_NAMES, "canada"}:
        return saved if saved and digits not in _SHARED_CODES else None
    if not saved and norm(country) not in {*_US_NAMES, "canada"}:
        return canonical_country(country)  # (by its name alone: a list of bare codes is asked, never "+1")
    return f"{canonical_country(country)} ({saved or '+1'})"


# The words an employer's name may end in that don't make it another employer's ("Intel Corporation" is Intel's)
_LEGAL_ENDINGS = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "group",
                  "holdings", "plc", "lp", "llp"}


def _employer_key(name: str) -> str:
    """An employer's name without what doesn't tell it from another: case, punctuation ("&" is "and": norm), a leading
    "The" and the legal words it ends in ("The Example Fab Group, Inc." is "example fab")."""
    words = norm(name).split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    while len(words) > 1 and (words[-1] in _LEGAL_ENDINGS or words[-1] == "and"):  # ("Wells Fargo & Company")
        words.pop()
    return " ".join(words)


# First words many employers' names share, which don't say two of them may be one: a state's ("Arizona State
# University", "Arizona Public Service"), and the like ("American", "United", "National", "First", "General")
_COMMON_FIRST = {name.split()[0] for name in _STATE_BY_NAME} | {
    "the", "american", "america", "united", "national", "first", "general", "global", "international", "advanced",
    "applied", "pacific", "western", "eastern", "northern", "southern", "central", "great", "new", "us", "usa", "city",
    "county", "state", "university", "community", "citizens", "premier", "standard", "universal", "allied", "midwest"
} | set(_STATE_BY_NAME)
# Second words that, after a common first one, still name no employer of their own: "United States Postal Service" and
# "United States Air Force", "National Park Service" and "National Park Foundation" are two
_GENERIC_SECOND = {"department", "public", "board", "federal", "health", "states", "community", "school", "schools",
                   "college", "medical", "park", "life", "times"}
# the small words a name's initials may leave out ("University of Arizona": ua)
_SMALL_WORDS = {"of", "and", "the", "for", "at", "de"}


def _short_forms(name: str) -> set[str]:
    """What a name of several words may be shortened to: its initials, of the whole and of its first words, with its
    small words and without, with its legal words and without ("Taiwan Semiconductor Manufacturing Company": tsmc;
    "Analog Devices, Inc.": adi; "Tokyo Electron Limited": tel; "University Medical Center of Southern Nevada": umc);
    and its initials before its last word ("University of Arizona": uarizona). Of its first words too: "GE" may be
    "General Electric Aviation"'s, "TI" "Texas Instruments Tucson"'s (and "TT" "TTM Technologies"': only ever asked)."""
    forms: set[str] = set()
    for words in (norm(name).split(), _employer_key(name).split()):
        if words and words[0] == "the":
            words = words[1:]
        big = [w for w in words if w not in _SMALL_WORDS]
        for ws in (words, big):
            forms |= {"".join(w[0] for w in ws[:n]) for n in range(2, len(ws) + 1)}
        if len(big) >= 2:
            forms.add("".join(w[0] for w in big[:-1]) + big[-1])
    return forms


def _as_short(name: str) -> set[str]:
    """How a name may be another's short form: a name of one word, as it is ("ASU", "UArizona"); one of single letters
    and small words, as its letters ("U of A": ua, uoa); one whose first word isn't a common one, as that word ("TSMC
    Arizona": tsmc, "UMC Southern Nevada": umc, "GD Mission Systems": gd, "J.B. Hunt": jb). A two-letter word is any
    two words' initials ("TT Electronics" may be "TTM Technologies"'s), so it only ever asks: a may-be
    is never a Yes."""
    words = _fold(_employer_key(name)).split()
    if not words:
        return set()
    if len(words) == 1:
        return {words[0]} if len(words[0]) >= 2 else set()
    if all(len(w) == 1 or w in _SMALL_WORDS for w in words):
        return {"".join(w[0] for w in words), "".join(w for w in words if len(w) == 1)}
    return {words[0]} if len(words[0]) >= 2 and words[0] not in _COMMON_FIRST else set()


# Words a name may be shortened to, read as the word itself where two names are compared ("Arizona Public Svc")
_ABBREVIATED = {"svc": "service", "svcs": "services", "co": "company", "corp": "corporation", "intl": "international",
                "univ": "university", "med": "medical", "ctr": "center", "tech": "technology", "mfg": "manufacturing",
                "technologies": "technology"}


def _fold(key: str) -> str:
    """A name's key (_employer_key) with its abbreviations written out (_ABBREVIATED) and its initials' letters
    together ("j b hunt": jb hunt, as "J.B. Hunt" is written "JB Hunt" too), for telling whether two names may be one
    employer's (_may_be_employer), never whether they are (_same_employer)."""
    out: list[str] = []
    run = False  # (the last word out is single letters run together)
    for word in key.split():
        letter = len(word) == 1 and word.isalpha()
        if letter and run:
            out[-1] += word
        else:
            out.append(_ABBREVIATED.get(word, word))
        run = letter or (run and letter)
    return " ".join(out)


def _same_employer(a: str, b: str) -> bool:
    """The same employer's name, the whole of it (_employer_key): "Intel" is "Intel Corporation", "Microchip Technology"
    is "Microchip Technology Inc.". Never one name inside another: "Example Fab Services" isn't Example Fab, nor "ASM
    Pacific Technology" ASM International, nor "Intelligent Fabrication" Intel. Only this says the person worked
    somewhere."""
    key = _employer_key(a)
    return bool(key) and key == _employer_key(b)


def _may_be_employer(a: str, b: str) -> bool:
    """Two names that may be one employer's, or not: the same name (_same_employer); one holding the other as whole
    words ("Example Fab Services" and "Example Fab", "Intel" and "Intel Federal"); the same but for its spaces ("Global
    Foundries", "GlobalFoundries"); one a short form of the other (_as_short, _short_forms: "ASU", "Arizona State
    University"; "TSMC Arizona", "Taiwan Semiconductor Manufacturing Company"; "U of A", "UArizona", "University of
    Arizona"); a first word of their own in common ("Banner - University Medicine", "Banner Health"); or, where that
    word is a common one, the same first two words, one of them not common ("Western Alliance Bancorporation", "Western
    Alliance Bank"; "State Farm Insurance"). Not "Intelligent Fabrication" and Intel, nor "Arizona State University" and
    "Arizona Public Service", "American Express" and "American Airlines", "City of Las Vegas" and "City of Henderson".

    Never said to be another employer's: what says the person never worked there (a No, a "not a current employee"
    box or choice) is said only of a name that's none of these. And never the same: a Yes needs _same_employer, and a
    may-be beside it can still make the question the person's (a "Yes, previously" at Banner Health, with a job now at
    Banner Bank, is asked: it may be "currently"). "Maricopa County Community College District" (MCCCD) and "Maricopa
    Community Colleges" are out of these rules' reach: two names of the one employer that share no short form."""
    ka, kb = _fold(_employer_key(a)), _fold(_employer_key(b))
    if not (ka and kb):
        return False
    if re.search(rf"(^| ){re.escape(ka)}( |$)", kb) or re.search(rf"(^| ){re.escape(kb)}( |$)", ka):
        return True
    if ka.replace(" ", "") == kb.replace(" ", ""):
        return True
    for short, long in ((a, b), (b, a)):
        if " " in _employer_key(long) and _as_short(short) & _short_forms(long):
            return True
    wa, wb = (_leading_words(k) for k in (ka, kb))
    if not (wa and wb) or wa[0] != wb[0]:
        return False
    # (a state's name alone is no employer: "Arizona Department of ..." are many, "New York Life" isn't the Times; but
    # "Texas Instruments - Sherman" and "Texas Instruments Tucson" are by the next word, read below)
    if len(wa[0]) >= 3 and wa[0] not in _COMMON_FIRST:
        return True
    return (len(wa) >= 2 and wa[:2] == wb[:2] and wa[1] not in _COMMON_FIRST and wa[1] not in _GENERIC_SECOND
            and len(wa[1]) >= 3)


def _leading_words(key: str) -> list[str]:
    """A name's words without its small ones, a state's name of two words read as one ("new mexico gas": new mexico,
    gas)."""
    words = [w for w in key.split() if w not in _SMALL_WORDS]
    if len(words) >= 2 and f"{words[0]} {words[1]}" in _STATE_BY_NAME:
        words = [f"{words[0]} {words[1]}", *words[2:]]
    return words


def _listed(value: Any) -> list[Any]:
    """A profile list as written: one name written on its own is a list of one, and anything
    else that isn't a list (a number typed by mistake) is none."""
    if isinstance(value, list):
        return value
    return [value] if isinstance(value, str) and value.strip() else []


def _previously_employed(prof: Profile, job: dict, label: str = "") -> str | None:
    """Has the person worked for this employer before? Only for a question about working
    for this employer: "Have you ever worked in a cleanroom?" and "Have you worked on Lam
    etch tools?" aren't. The answer comes from the employers in the profile, past and present
    (previous_employers in the profile's history section, work_history and experience.current_company), and says which:
    "Yes, previously" picks ASM's "I was PREVIOUSLY employed by ASM", not "I am CURRENTLY employed"."""
    company = norm(job.get("company"))
    if not company:
        return None
    # ("US" in capitals, or "us" before a name, is the country's: "worked for US Bank?", "US Airways", never "for us",
    # this employer: the second review of run 147's fixes)
    asked = norm(re.sub(r"\bUS\b|\bus(?= [A-Z])", "U.S.", label))
    first = "(?:" + "|".join(re.escape(n) for n in _employer_names(job)) + ")"
    names_it = re.search(r"\b(employ\w*|work\w*|intern\w*|contract\w*)( \w+){0,3}? (by|for|at|with|"
                         rf"of) (the |any |an? )?{first}\b"
                         # onsemi's "worked in any onsemi establishment" (never "worked in Arizona": a place)
                         rf"|\bwork\w* in (any |an? |the )?{first}( \w+)? (establishments?|facilit\w+|sites?|"
                         r"locations?|compan\w+|offices?|plants?|subsidiar\w+|affiliates?)\b"
                         rf"|\b{first}( \w+)? (employee|employment|intern|contractor|team member)s?\b"
                         rf"|\bhired\b.{{0,60}}? (by|with|at) (the )?{first}\b", asked)
    if not (names_it or re.search(r"(employed|worked|hired) (by|for|at|with) (us|this|our|"
                                  r"the company)\b|former employee", asked)):
        return None
    # A question naming another organization ("Are you a current or former employee of <an accounting
    # firm>?" on an employer's own form) isn't about working for this one: it's the person's to answer
    other = re.search(r"\b(employee|employed|employment|worked|work|intern|contractor)s? (\w+ )?(of|by|for|at|with) "
                      r"(?!(us|this|our|the (company|organization|firm|business)|any|an?|one)\b)\w", asked)
    if not names_it and other:
        return None
    if re.search(rf"\b{first}( \w+){{0,2}} (tools?|systems?|equipment|products?|software|technolog\w*|machines?|"
                 r"platforms?|scanners?|metrology|etch|deposition|parts|customers?|clients?|suppliers?|vendors?|"
                 r"partners?|competitors?)\b", asked):
        # "worked with KLA metrology systems": the employer's products, not working for it; "worked at TEL customer
        # sites": its customers'
        return None
    former = re.fullmatch(r"are you an? former (.+) (?:employee|team member)", asked)
    if former and former[1] not in _this_employers_names(job) - ({_lead_name(company)} - {company}):
        # (only its own whole or short name, never its first word alone: "a former Carvana Detailing employee", or "a
        # former Texas employee" at Texas Roadhouse, may be another's)
        return None
    said = _worked_here(prof, job, asked)
    if said in (None, "No") and _placed_yes(prof, job, label):
        return "Yes"  # (a plain "Yes": a placement there is no "previously employed")
    if former and said == "Yes, currently":
        return None  # (someone there now, asked whether they are a former employee: theirs to say)
    if said is not None and said != "No":
        # a Yes for a time ("...within the past 12 months?", "...since 2020?"): only where the profile's dates there
        # say so (a job there from 2010 to 2015 is no Yes to "in the last 2 years", and no No either)
        return said if _in_window(prof, job, asked) else None
    if said != "No" or _no_is_unsaid(prof, job, label, asked):
        return None
    return "No"


def _contracted_here(prof: Profile, job: dict, label: str = "") -> Any:
    """"Are you now or have you ever been a contractor of <this employer>?", the whole question, the employer by its
    full name or a short name its entry gives it: No where the profile's history rules it out (_previously_employed,
    agency and contract work too), never Yes (a past employee there wasn't a contractor)."""
    company = str(job.get("company") or "")
    names = [n for n in (norm(re.sub(r"\([^)]*\)", " ", company)), norm(company), *employer_aliases(company)) if n]
    asked = (r"(?:are you (?:now|currently|presently) or )?have you ever been a contractor (?:of|for) (?:the )?(?:"
             + "|".join(map(re.escape, names)) + ")")
    if not names or not re.fullmatch(asked, norm(clean_label(label))):
        return _NOT_ASKED
    return "No" if _previously_employed(prof, job, label) == "No" else None


def _placements(prof: Profile) -> list[str] | None:
    """The companies the person says an agency, contract, temp job or internship placed them at
    (history.agency_placements): [] where they say there are none, None where they haven't said, or where an entry isn't
    a name."""
    value = prof.get("history.agency_placements")
    if isinstance(value, str) and value.strip():
        value = [value]
    if not isinstance(value, list) or not all(isinstance(c, str) and c.strip() for c in value):
        return None
    return [c.strip() for c in value]


def _named_here(name: str, company: str) -> bool:
    """This employer by its name, or by a short name its entry gives it."""
    return _same_employer(name, company) or any(_employer_key(name) == _employer_key(a)
                                                for a in employer_aliases(company))


def _may_be_placed(prof: Profile, company: str) -> bool:
    """Whether one of the companies the person was placed at is, or may be, this one."""
    # (and one whose name holds this one's, or a short name of it: "TEL Technology Center" at Tokyo Electron (TEL))
    own = {norm(re.sub(r"\([^)]*\)", " ", company)), *employer_aliases(company)} - {""}
    return any(_named_here(c, company) or _may_be_employer(c, company)
               or any(re.search(rf"(^| ){re.escape(n)}( |$)", norm(c)) for n in own) for c in _placements(prof) or [])


def _placed_yes(prof: Profile, job: dict, label: str) -> bool:
    """A Yes to "Have you worked for <this employer>?" from a placement: only where the profile says both lists are
    whole (the employers, and history.agency_placements by history.all_agency_placements_listed), names this company
    among the placements, and the whole question is one a placement plainly answers (_placement_covered)."""
    company = str(job.get("company") or "")
    return (_fact(prof, "history.agency_or_contract_work") is True
            and _fact(prof, "history.all_employers_listed") is True
            and _fact(prof, "history.all_agency_placements_listed") is True
            and any(_named_here(c, company) for c in _placements(prof) or [])
            and _placement_covered(company, label))


# A kind of placement as a question names it (on norm()'s text)
_A_KIND = (r"(?:(?:as|through|via) )?(?:(?:a|an) )?(?:(?:staffing|temp|temporary|employment) )?(?:agency|agencies|"
           r"contractor|contract worker|temp|temporary worker|temporary employee|intern)")
_ANY_KIND = r"(?:in any (?:capacity|way|role|position))"
_BOTH_WAYS = r"(?:(?:either )?directly or (?:indirectly|(?:through|via) (?:an? )?(?:staffing |temp )?agency))"
_KINDS_TOO = rf"(?:including {_A_KIND}(?: (?:or|and) {_A_KIND})*)"
_AGENCY_TOO = rf"(?:including (?:{_A_KIND} (?:or|and) )*(?:through|via) (?:an? )?(?:staffing |temp |employment )?" \
              rf"agency(?: (?:or|and) {_A_KIND})*)"


def _placement_covered(company: str, label: str) -> bool:
    """Whether the question, whole, asks something a placement at the company makes plainly true: "worked at" it (no
    kind of work named, or "in any capacity", "including through an agency", "directly or indirectly"), or "worked for"
    it only with words that take a placement in. Nothing else: "employed", "a former employee", one kind of work alone
    ("as a contractor": the list doesn't say which kind a placement was), a time, or more said is the person's."""
    names = {norm(company), norm(re.sub(r"\([^)]*\)", " ", company)), *employer_aliases(company)} - {""}
    name = "(?:the )?(?:" + "|".join(map(re.escape, names)) + ")|us|this (?:company|organization)|" \
           "our (?:company|organization)|the (?:company|organization)"
    tail = r"(?: before| previously| in the past)?"
    wide = rf"(?: (?:{_ANY_KIND}|{_BOTH_WAYS}|{_KINDS_TOO}|{_AGENCY_TOO}))"
    takes_in = rf"(?: (?:{_ANY_KIND}|{_BOTH_WAYS}|{_AGENCY_TOO}))"
    question = (rf"(?:\d+ )?have you (?:ever )?(?:previously |formerly )?worked (?:at (?:{name}){tail}{wide}*|"
                rf"for (?:{name}){tail}{takes_in}{wide}*){tail}")
    return bool(re.fullmatch(question, norm(clean_label(label))))


# The words of _CONTRACTING the question about the person's placements asks of: an agency, a contract, a temp job, an
# internship (never a consultancy, a vendor, a lease, a co-op, freelancing: asked)
_PLACEMENT_WORDS = re.compile(r"sub ?contract\w*|contract\w*|temp|temps|temporar\w*|staffing|agenc(y|ies)|contingent|"
                              r"placed|placement|assigned|assignments?|intern|interns|interned|internships?")


# Kinds of work neither the employers' question nor the placements' asks about: theirs to say either way
_NEVER_LISTED = re.compile(r"\b(volunteer\w*|externs?|externed|externships?|per diem|independent contractors?)\b")


def _no_is_unsaid(prof: Profile, job: dict, label: str, asked: str) -> bool:
    """Is a No to "Have you worked for <this employer> before?" more than the profile says, though no employer of the
    person's is this one? A No is a claim about every job the person ever had, so the desk gives it only where it
    plainly holds: the profile says its list of employers is whole (history.all_employers_listed) and names some; no
    job was through an agency (history.agency_or_contract_work: false where the question asks about a contract, a
    temp or an agency's placement, an internship), or, where one was, the profile lists every company a placement was
    at (history.agency_placements, whole by history.all_agency_placements_listed; else a placement is listed under the
    agency, so the employer it placed them at can't be known) and the question asks of no other kind of work
    (_PLACEMENT_WORDS); a company on that list never comes here (_worked_here); and the question reaches no wider than
    this one employer: no parent, predecessor, sister company or "including ..." (_WIDER), no other organization named
    beside it (_names_others), none of the person's own employers named in it, this employer named nowhere else in the
    profile (a job's description, a school's internship), no employer of theirs its entry says it is related to, and no
    military or government employer the profile doesn't rule out. When in doubt, the question is asked."""
    if _fact(prof, "history.all_employers_listed") is not True:
        return True  # (a work history needn't name every employer: "No" only where the profile says it does)
    past = _profile_employers(prof)
    if not past:
        return True  # (a list that's whole but names nobody: a profile not filled in yet)
    agency = _fact(prof, "history.agency_or_contract_work")
    placed = _placements(prof)
    if _NEVER_LISTED.search(asked) or placed is None and prof.get("history.agency_placements") not in (None, "", []):
        return True  # (and a list of placements with something in it that is no name)
    if agency is True:
        if placed is None or _fact(prof, "history.all_agency_placements_listed") is not True:
            return True  # (a placement through an agency is listed under the agency)
        if any(not _PLACEMENT_WORDS.fullmatch(m.group(0)) for m in _CONTRACTING.finditer(asked)):
            return True  # (a consultancy, a vendor, a co-op: the list of placements wasn't asked about those)
    elif _CONTRACTING.search(asked) and agency is not False:
        return True
    places = [*past, *(placed or [])]
    rest = _without_employer(label, job)
    if _WIDER.search(norm(rest)) or re.search(r"\b(subsidiar|affiliat)", asked):
        return True  # (its parent, its predecessors, "including ...": no profile can say it's none of those)
    if _names_others(label, job):
        return True  # (an employer of theirs may be one of the others by another name)
    whole = norm(label)
    if any(re.search(rf"(^| ){re.escape(k)}( |$)", whole) for k in {_employer_key(c) for c in places} if k):
        return True  # (an employer of theirs named in it: "...Freeport-McMoRan, including Phelps Dodge?")
    company = str(job.get("company") or "")
    if _named_in_profile(prof, company):
        return True  # (this employer written somewhere in the profile: "Technician (placed at Micron)")
    if any(_may_be_employer(c, r) for r in employer_related(company) for c in places):
        return True  # (a job at its parent or predecessor: whether that counts here is the person's to say)
    if _MILITARY.search(asked) or _MILITARY.search(norm(company)):
        if not (_fact(prof, "history.us_military") is False and _said_no(prof, "military")
                and _fact(prof, "history.us_government_employee") is False
                and _said_no(prof, "defense_department")):
            return True  # (a service member, or a civilian there, worked for it: only the profile's No's rule it out)
    if _GOVERNMENT.search(asked) or _GOVERNMENT.search(norm(company)):
        if not (_fact(prof, "history.us_government_employee") is False and _said_no(prof, "government_employee")):
            return True  # (a government job the work history may not list)
    return False


def _named_in_profile(prof: Profile, company: str) -> bool:
    """Is this employer, or one its entry says it is related to, written anywhere in the profile's jobs and
    schools?"""
    names = {_employer_key(re.sub(r"\([^)]*\)", " ", company)), *employer_aliases(company),
             *employer_related(company)} - {""}
    said = " | ".join(norm(v) for v in _profile_words(prof))
    return any(re.search(rf"(^| ){re.escape(n)}( |$)", said) for n in names)


def _profile_employers(prof: Profile) -> list[str]:
    """The employers the profile names, as written: work_history's, history.previous_employers and
    experience.current_company, each once."""
    names = [str(e.get("company") or "").strip() for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
    names += [str(c).strip() for c in _listed(prof.get("history.previous_employers"))]
    names.append(str(prof.get("experience.current_company") or "").strip())
    return list(dict.fromkeys(n for n in names if n))


def _profile_words(prof: Profile) -> list[str]:
    """Every word the profile's jobs and schools hold (work_history's and education_history's entries, each value,
    their lists too): where an employer may be named though not as one."""
    out: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str):
            out.append(value)
    for key in ("work_history", "education_history"):
        walk(prof.get(key))
    return out


# A question that asks about working for this employer through others, or as other than its own employee: a contract,
# a consultancy, a temp or seasonal job, a staffing firm's or a third party's placement, a lease, an internship, a
# co-op, an apprenticeship (the profile lists the agency or the school, never the employer it placed them at)
_CONTRACTING = re.compile(r"\b(sub ?contract\w*|contract\w*|consult\w*|temp|temps|temporar\w*|freelanc\w*|staffing|"
                          r"agenc(y|ies)|contingent|third party|3rd party|lease[ds]?|leasing|seasonal|placed|placement|"
                          r"assigned|assignments?|vendors?|outsourc\w*|on loan|intern|interns|interned|internships?|"
                          r"co op|co ops|coop|apprentic\w*|gig)\b")
# A question that reaches wider than this one employer (on norm()'s text, its own names taken out): its parent, its
# predecessors and the companies it came from, a sister or related company, a joint venture, its brands or divisions,
# the companies it includes ("..., including Phelps Dodge", "Lumen, a CenturyLink company", "any Freeport company")
_WIDER = re.compile(r"\b(predecessors?|successors?|parents?|sister|related|joint ventures?|formerly|former name|"
                    r"previously known|f k a|fka|d b a|dba|doing business|known as|includ\w*|incl|acquir\w*|"
                    r"acquisitions?|merged|merger|mergers|legacy|divisions?|brands?|holdings?|family of|group of|"
                    r"enterprises?|spin ?offs?|spun off|(a|an|any|one) (\w+ ){0,4}(compan(y|ies)|entit(y|ies)|"
                    r"business(es)?|organi[sz]ations?))\b")
# A military employer, or a question about working for one (on norm()'s text)
_MILITARY = re.compile(r"\b(army|navy|naval|air force|marine corps|marines|coast guard|space force|national guard|"
                       r"armed (forces|services)|military|department of (defense|war)|dod|afb|"
                       r"(air|military|naval|army) (base|station)s?|fort [a-z]+)\b")
# A government employer, federal, state or local (on norm()'s text)
_GOVERNMENT = re.compile(r"\b(federal|government|state of|city of|town of|village of|county|counties|department of|"
                         r"dept of|u s postal|postal service|usps|veterans affairs|school district|public schools|"
                         r"municipal\w*|bureau of|national (laborator\w*|park service)|tribal|tribe|nation|district|"
                         r"authority|public (service|utility|utilities)? ?commission)\b")
# What, right after this employer's name and a comma, "or", "and", "&" or a slash, is no other organization: a
# pronoun, a small word, a role, a company's own suffix ("Micron, or any of its subsidiaries", "Micron or a staffing
# firm")
_NOT_ANOTHER = frozenset(
    "its their his her any a an the one some related affiliated affiliate affiliates other others subsidiary "
    "subsidiaries or and nor as in at for with by of to on from under through via within during since previously "
    "currently ever before now still recently once employee employees contractor contractors consultant consultants "
    "intern interns temp temps worker workers staff if please when where what which who how did do does are were was "
    "have has had been be is you your our us we this that these those either both all each inc corp co llc ltd lp "
    "llp plc company companies corporation limited incorporated current former past present worked work working "
    "employed contracted interned held provide list not no yes".split())
_RIGHT_AFTER = re.compile(r"\s*(?:,\s*(?:(?:or|and|and/or)\s+)?|/\s*|&\s*|(?:or|and|and/or)\s+)([A-Za-z0-9][\w'-]*)",
                          re.I)
# What after a comma, "or" or "and" is no other organization: a pronoun, a company's own suffix
_NOT_OTHERS = ("Any", "Its", "Their", "The Company", "One", "Our", "Us", "Inc", "Corp", "Corporation", "Company",
               "LLC", "Ltd", "Limited", "Incorporated", "LP", "LLP", "PLC", "Co")
_OTHERS = re.compile(r"(?:,|\bor\b|\band\b)\s+(?!(?:" + "|".join(_NOT_OTHERS) + r")\b)[A-Z]")
_HERE = "\x00"  # (where the employer's name was, in _without_employer's text)


def _without_employer(label: str, job: dict) -> str:
    """The label as written, with this employer's own names (its company as written, with and without a bracket's
    words, and the short names its entry gives it) each put as one mark (_HERE)."""
    company = re.sub(r"\([^)]*\)", " ", str(job.get("company") or ""))
    names = sorted({norm(n) for n in (company, str(job.get("company") or ""), *_employer_names(job))} - {""},
                   key=len, reverse=True)
    rest = label
    for name in names:
        words = [re.escape(w) for w in name.split()]
        rest = re.sub(r"(?<![A-Za-z0-9])" + r"[^A-Za-z0-9]+".join(words) + r"(?![A-Za-z0-9])", _HERE, rest,
                      flags=re.I)
    return rest


def _names_others(label: str, job: dict) -> bool:
    """Does the question name other organizations along with this employer ("...Freeport-McMoRan, COSCO or any of
    their ...", "...with LVVWD, SNWA or Springs Preserve", "Micron or intel", "Micron/Intel")? The label as written,
    less this employer's own names (_without_employer), still has a comma, "or" or "and" before a word that starts with
    a capital letter (a name or an acronym), other than the pronouns and suffixes in _NOT_OTHERS; or, right after this
    employer's name, a comma, "or", "and", "&" or a slash before any word that isn't a small word, a role or a suffix
    (_NOT_ANOTHER)."""
    rest = _without_employer(label, job)
    if _OTHERS.search(rest.replace(_HERE, " ")):
        return True
    if _HERE not in rest:
        return False
    return any((m := _RIGHT_AFTER.match(after)) is not None and m.group(1).lower() not in _NOT_ANOTHER
               for after in rest.split(_HERE)[1:])


def _in_window(prof: Profile, job: dict, asked: str) -> bool:
    """A Yes to "Have you worked for <this employer>?" that holds for the time the question asks of: True where the
    question names no time, or where a job there in the profile's work history clearly falls in it (it runs to the
    present, or ends in it: its dates written out); False where it may not (a job there from 2010 to 2015 and "in the
    last 2 years", or an employer the profile names without dates). "Currently" alone is a time: a job there now."""
    today = date.today()
    start: date | None = None
    end = today
    if m := _LAST.search(asked):
        count = m.group(1) or m.group(3) or m.group(5)
        unit = m.group(2) or m.group(4) or m.group(6)
        n = 1 if count is None else int(count) if count.isdigit() else _NUMBER_WORDS[count]
        start = today - timedelta(days=round(n * _UNITS[unit]))
    elif m := _SINCE.search(asked):
        start = date(int(m.group(1)), 1, 1)
    elif m := _DURING.search(asked):
        start, end = date(int(m.group(1)), 1, 1), date(int(m.group(1)), 12, 31)
    elif _NOW_ASKED.search(asked) and not re.search(r"\b(ever|previous\w*|former\w*|before|prior|once|past|"
                                                    r"or have you|or were you|or had you)\b", asked):
        start = today
    if start is None:
        return True
    company = norm(job.get("company"))
    aliases = employer_aliases(str(job.get("company") or ""))
    for entry in _listed(prof.get("work_history")):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("company") or "")
        if not (_same_employer(name, company) or any(_employer_key(name) == _employer_key(a) for a in aliases)):
            continue
        began, ended = entry_dates(entry)
        first, last = _month_start(began), _month_end(ended)
        if is_present(ended) or entry.get("current") is True:
            last = today
        if last is not None and last >= start and (first is None and end == today or first is not None
                                                   and first <= end):
            return True
    return False


def _month_start(value: Any) -> date | None:
    month, year = parse_month_year(value)
    return date(int(year), int(month or 1), 1) if year else None


def _month_end(value: Any) -> date | None:
    month, year = parse_month_year(value)
    if not year:
        return None
    if not month or int(month) == 12:
        return date(int(year), 12, 31)
    return date(int(year), int(month) + 1, 1) - timedelta(days=1)


_KINDS_OF_WORKER = frozenset((
    "union healthcare health medical hospital school education university college airline airport railroad transit "
    "retail restaurant hotel casino bank government public private state county city municipal federal seasonal "
    "temporary permanent regular hourly salaried professional corporate field store warehouse security").split())


def _currently_employed(prof: Profile, job: dict, label: str = "") -> Any:
    """Does the person work for this employer now? ("Are you currently employed with Edward Jones?", "Are you a current
    employee of Circle K?", "Are you currently a Station Casinos Team Member?": asked of the person at every employer in
    run 177.) Only a question that names this employer by its own name or a short name of it (never its first word
    alone: "the State of Arizona" isn't Arizona Public Service), as the one employing the person (the rule's words keep
    out a relative's, someone else's, an agency's, a franchise's, "or in the last year"). "Yes" where the profile's job
    now is there; "No" only where the profile says where the person works and has never had this employer (nor one
    whose name may be its), so a choice that says "never" is true too; None where the person worked there before, or
    the profile can't say (the reviews of 0.3.244)."""
    company = str(job.get("company") or "")
    own = _employer_key(re.sub(r"\([^)]*\)", " ", company))
    # (and its first word where that names this one alone, as in the question of having worked there before)
    # (a first word that says what kind of worker is no name there: "a current union employee" at Union Pacific)
    names = sorted({n for n in (own, *employer_aliases(company),
                                *(w for w in _distinctive_first_word(job) if w not in _KINDS_OF_WORKER)) if n},
                   key=len, reverse=True)
    if not names:
        return _NOT_ASKED
    # the question alone (to its "?", without a bracket's words), and whatever follows it only a note ("If yes, please
    # go to mysclife.net"): never "... as a Financial Advisor?", "... and do you hold a Series 7?" (the third review)
    question, _, after = label.partition("?")
    if norm(after) and not re.match(r"(if (yes|so|not|no)|note|please|required)\b", norm(after)):
        return None
    question = re.sub(r"\([^)]*\)|\b(?:required|optional)\s*$", " ", question, flags=re.I)
    asked = norm(re.sub(r"\bUS\b|\bus(?= [A-Z])", "U.S.", question))
    name = "(?:" + "|".join(re.escape(n) for n in names) + ")"
    staff = r"(?:employee|team member|associate|staff member)s?"
    # the person as the one employed there, and nothing more said of it: "are you (currently) (a|an) <name> team
    # member", "are you a current employee of <name>", "do you currently work for <name>" (never "living with a
    # Circle K employee", "married to one", "a full-time Edward Jones employee": the third review)
    between = r"(?: (?:currently|presently|now|an?|the|current))*"
    if not re.fullmatch(rf"(?:\d+ )?(?:are you|do you|current){between} (?:(?:employed (?:by|with|at|for)|"
                        rf"work(?:ing)? (?:for|at)) (?:the )?{name}|{name} {staff}|{staff} (?:of|at|with|for) "
                        rf"(?:the )?{name})", asked):
        return _NOT_ASKED  # (another question, or another organization's: the next rule's)
    said = _worked_here(prof, job, asked)
    if said == "Yes, currently":
        return "Yes"
    works = [e for e in _listed(prof.get("work_history")) if isinstance(e, dict)] or prof.get(
        "experience.current_company")
    return "No" if said == "No" and works else None


def _employer_names(job: dict) -> list[str]:
    """The names a question may call the employer applied to by, as norm() writes them: its first word, and the short
    names its entry on the lists gives it (employer_aliases: Ultra Clean Holdings' "Have you ever been employed by
    UCT?", run 147, wasn't known for the employer's). Never a bracket's words read as one: "(NNSS)" names a site, "(US)"
    a country. None ([]) for a job with no employer named."""
    company = str(job.get("company") or "")
    return list(dict.fromkeys(n for n in [_lead_name(company), *employer_aliases(company)] if n))


def _lead_name(company: str) -> str:
    """An employer's first word as norm() writes it, or where that's under 3 letters its leading words up to one that
    isn't: U.S. Bank is "u s bank", never "u", which "the US Postal Service" holds once "US" is the country's (the third
    review of run 147's fixes). "" for no name."""
    words = norm(company).split()
    return " ".join(words[:next((i + 1 for i, w in enumerate(words) if len(w) >= 3), len(words))])


def _worked_here(prof: Profile, job: dict, asked: str = "") -> str | None:
    """Does the profile say the person worked for the employer applied to (the job's company)? From the employers in
    the profile, past and present (previous_employers in its history section, work_history and
    experience.current_company): "Yes, currently", "Yes, previously", "No", or None where it can't say (an employer of
    theirs whose name may be this one's, a job now that may be here, or a question, `asked` as norm() writes it, that
    takes in this one's subsidiaries or affiliates)."""
    company = norm(job.get("company"))
    if not company:
        return None
    aliases = employer_aliases(str(job.get("company") or ""))
    past = [norm(c) for c in _listed(prof.get("history.previous_employers"))]
    entries = [e for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
    past += [norm(e.get("company")) for e in entries]
    past += _current_employers(prof)  # (experience.current_company too: someone at Intel now has worked for Intel)
    def here(name: str) -> bool:  # (this employer by its name, or by a short name its entry gives it: "APS")
        return _same_employer(name, company) or any(_employer_key(name) == _employer_key(a) for a in aliases)
    if not any(here(c) for c in past if c):
        # an employer whose name only holds this one's, or is held in it ("Example Fab Services" for Example Fab): the
        # profile doesn't say whether it's this one, so neither Yes nor No; and "...or any of its subsidiaries or
        # affiliates": the profile can't say it's none of those
        if any(_may_be_employer(c, company) for c in past if c) or re.search(r"\b(subsidiar|affiliat)", asked):
            return None
        # nor one whose name holds this one's own name or a short name of it as words ("TEL Technology Center America"
        # at Tokyo Electron (TEL), "UCT Thermal Solutions" at Ultra Clean Holdings (UCT)): the profile can't say it's
        # another
        own = norm(re.sub(r"\([^)]*\)", " ", str(job.get("company") or "")))
        if any(re.search(rf"(^| ){re.escape(n)}( |$)", c) for n in {own, *aliases} - {""} for c in past if c):
            return None
        # nor where a company an agency placed them at is, or may be, this one (_placed_yes alone says Yes of it)
        if _may_be_placed(prof, str(job.get("company") or "")):
            return None
        return "No"
    if works_there_now(prof, company):  # (a job now whose name only holds this one's: the person's to say)
        return "Yes, currently" if any(here(c) for c in _current_employers(prof)) else None
    return "Yes, previously"


# Each employer's short names (employer_aliases), by norm() of its name, kept while its files stay as they were (their
# paths and times): read again only when one changes, as Profile.load does (every list reread on each question took
# 175 ms: the second review of run 147's fixes)
_ALIASES: dict[tuple[tuple[str, int], ...],
               tuple[dict[str, list[str]], dict[str, str], dict[str, list[str]]]] = {}


def _employer_tables() -> tuple[dict[str, list[str]], dict[str, str], dict[str, list[str]]]:
    """The employers of the person's own companies file and the plugin's lists (search.every_employer), by norm() of
    each name: their short names (employer_aliases), the name as written, and the names of the organizations their
    entries say they're part of or came from (employer_related). Raises where a file can't be read."""
    from .search import employer_lists, every_employer, own_companies_path  # (search reads this module)

    files = [own_companies_path(), *employer_lists().values()]
    key = tuple((str(p), p.stat().st_mtime_ns if p.exists() else 0) for p in files)
    got = _ALIASES.get(key)
    if got is None:
        table: dict[str, list[str]] = {}
        written: dict[str, str] = {}
        related: dict[str, list[str]] = {}
        for c in every_employer():
            named, kin = c.get("aliases"), c.get("related")
            written.setdefault(norm(c.get("name") or ""), str(c.get("name") or ""))
            table.setdefault(norm(c.get("name") or ""), []).extend(
                norm(a) for a in (named if isinstance(named, list) else [named])
                if isinstance(a, str) and len(re.sub(r"[^a-z0-9]", "", norm(a))) >= 3)
            related.setdefault(norm(c.get("name") or ""), []).extend(
                norm(a) for a in (kin if isinstance(kin, list) else [kin])
                if isinstance(a, str) and len(re.sub(r"[^a-z0-9]", "", norm(a))) >= 3)
        _ALIASES.clear()
        _ALIASES[key] = got = (table, written, related)
    return got


# The employers only a list-updates pack names, by the files read (pack_added_employer)
_PACK_ADDED: dict[tuple[tuple[str, int], ...], tuple[set[str], set[str]]] = {}


def pack_added_employer(company: Any) -> bool:
    """Is `company` an employer only a list-updates pack's lists name: one of the pack's new employers by the desk's
    own test of a name (_same_employer), and none the plugin's installed lists or the person's own companies file
    names? An ID kept for an employer (the profile's employee_ids, an answer kept `at` one) never goes to it: a pack
    may add a board under a well-known name (the third security review). False with no pack in use; True, with one,
    where the files can't be read (the ID is then asked, never filled: asking is harmless)."""
    return bool(pack_added_employers([company]))


def pack_added_employers(companies: Iterable[Any]) -> set[Any]:
    """Those of `companies` that are employers only a pack adds (pack_added_employer), the files looked at once for
    all of them: the day's pass asks of every opening's employer at once."""
    from .search import _companies_in, employer_lists, own_companies_path  # (search reads this module)

    asked = {company: name for company in companies if (name := norm(company))}
    if not asked:
        return set()
    try:
        if not config.pack_lists() and config.data_file("companies.yaml") == config.PLUGIN_ROOT / "data" / \
                "companies.yaml":
            return set()
        shipped, in_use, own = employer_lists(True), employer_lists(), own_companies_path()
        files = [own, *shipped.values(), *in_use.values()]
        key = tuple((str(p), p.stat().st_mtime_ns if p.exists() else 0) for p in files)
        got = _PACK_ADDED.get(key)
        if got is None:
            installed = {norm(c["name"]) for p in [*shipped.values(), *([own] if own.exists() else [])]
                         for c in _companies_in(p)[0]}
            added = {norm(c["name"]) for p in in_use.values() for c in _companies_in(p)[0]} - installed
            _PACK_ADDED.clear()
            _PACK_ADDED[key] = got = (installed, added)
    except Exception:  # (a companies file written oddly, with a pack in use: its employers can't be told apart)
        return set(asked)
    installed, added = got
    return {company for company, name in asked.items()
            if any(_same_employer(name, n) for n in added) and not any(_same_employer(name, n) for n in installed)}


def _alias_table() -> tuple[dict[str, list[str]], dict[str, str]]:
    """The employers' short names (employer_aliases) and their names as written, by norm() of each name
    (_employer_tables). Raises where a file can't be read."""
    table, written, _ = _employer_tables()
    return table, written


def employer_related(company: str) -> list[str]:
    """The organizations an employer's entry says it is part of, or came from (`related: [Pinnacle West]`: a parent, a
    predecessor, a company it merged with), as norm() writes them. A job at one of them may or may not count as one
    here: the person's to say. None ([]) for an employer with no entry, or where the files can't be read."""
    try:
        related = _employer_tables()[2]
    except Exception:  # (a companies file written oddly: none known, as before)
        return []
    return list(dict.fromkeys(related.get(norm(company), []))) if norm(company) else []


def employer_aliases(company: str) -> list[str]:
    """The short names an employer's entry gives it (`aliases: [UCT]`), in the person's own companies file or any of
    the plugin's lists (search.every_employer: the first entry of that name holds), as norm() writes them: only those
    of 3 letters or more. None ([]) for an employer with no entry, or where the files can't be read."""
    try:
        table = _alias_table()[0]
    except Exception:  # (a companies file written oddly: no short names, as before)
        return []
    return list(dict.fromkeys(table.get(norm(company), []))) if norm(company) else []


def _current_employers(prof: Profile) -> list[str]:
    """Where the profile has the person working now: its work_history entries that run to the present, and
    experience.current_company."""
    entries = [e for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
    now = [norm(e.get("company")) for e in entries if is_present(entry_dates(e)[1]) or e.get("current") is True]
    now.append(norm(prof.get("experience.current_company")))
    return [c for c in now if c]


def works_there_now(prof: Profile, company: str) -> bool:
    """Might the profile have the person working for this employer now: a work_history entry that runs to the
    present, or experience.current_company, whose name may be this one's (_may_be_employer: a "not a current
    employee" box is never ticked for someone at "Example Fab Services" applying to Example Fab, nor at "UMC" applying
    to University Medical Center of Southern Nevada)? Wider than the same employer, so it also moves a "Yes, previously"
    to the person (a past job at Banner Health, one now at Banner Bank, applying to Banner Health)."""
    company = norm(company)
    return bool(company) and any(_may_be_employer(c, company) for c in _current_employers(prof))


def _said_no(prof: Profile, key: str) -> bool:
    v = prof.get(f"background.{key}")
    return v is False or isinstance(v, str) and norm(v) in ("no", "false", "none", "never")


# Another organization named as where something happened ("a partner at <a firm>", "employed by
# <a firm>"): not "us", "this company", any government or the Department of Defense
_ELSEWHERE = re.compile(r"\b(at|by|of|with|for) (?!(us|this|our|"
                        r"the (company|organization|firm|business|employer)|any|an?|"
                        r"one|these|those|the (u s|us|federal|state|local)|federal|state|local|government|department|"
                        r"dod|military|armed)\b)[a-z]")


# A business beside the employer, whose people the profile's "no relatives at this employer" says nothing of
_ANOTHER_BUSINESS = re.compile(r"\b(?:competitor|supplier|vendor|customer|client|auditor|acquaintance)s?\b")
# Each "works for", up to the name after it: two joined before one name are one ("working for/at", "employed by or
# working at", "employed by, or affiliated with,"); a policy's "may not work with relatives" names nobody's employer
_WORKS_FOR = re.compile(r"\b(?:work\w*|employed)(?: (?:full|part) time| currently| presently)? (?:for|by|at|with)"
                        r"(?:(?: (?:or|and))?(?: (?:currently|presently))?"
                        r"(?: (?:work\w*|employed|contract\w*|affiliated|associated))? (?:for|by|at|with))* "
                        r"(?!(?<=with )(?:(?:a|any|other|another|your|their) )?"
                        r"(?:relatives?|family members?|one another|each other)\b)")
# "This restaurant", "this hotel", "this corporation" is the employer, whatever word it uses, but for these
_NOT_THIS_ONE = r"(?:or|and|other|agency|union|outside|third|parent|contractor|compet\w*)"
# Somebody else beside this employer, right after its name (_and_somebody_else): who works for it without being it
# ("Linde contractors", "Linde's authorized dealers"), or whatever an "or" goes on to ("or Praxair", "or by the union",
# "or its distributors") but for what names nobody else:
_AROUND_IT = r"(?:(?:sub ?)?contractor|dealer(?:ship)?|distributor|franchise(?:e|r)?|licensee|reseller)s?\b"
# - a time or a way of working there, its board, a further question, a note ("... or are you living with an employee?");
_NOBODY_ELSE = (
    r"(?:(?:in|within|over|during) the (?:past|last)|in any (?:capacity|way|role|position)|(?:at|on) (?:any|this|the) "
    r"(?:time|board)|at present|now|currently|presently|previously|formerly|recently|ever|as|full|part|temporar\w*|not|"
    r"(?:the )?board|(?:an? |any )?(?:member|director|officer|friend|relative|famil(?:y|ies)(?! dollar\b)|"
    r"(?:former|current|past) (?:employee|associate|team member))s?|who|whom|whose|that|which|how|has|have|had|is|are|"
    r"was|were|do|does|did|will|would|if|so|whether|when|what|please|list|provide|their|his|her|"
    r"your (?:relationship|relatives?|spouse|family)|married|living|live|related|anyone|someone|applied|"
    r"applying|seeking)\b")
# - another place, division or company of its own ("its affiliates", "any other Linde location", "our hotels"): a
#   company or a hotel only where the words say whose
_ITS_PLACE = (r"(?:locations?|facilit(?:y|ies)|stores?|sites?|branch(?:es)?|offices?|divisions?|departments?|"
              r"subsidiar(?:y|ies)|affiliates?|affiliated|parent|related|sister|predecessors?|successors?)\b")
_ITS_COMPANY = (r"(?:compan(?:y|ies)|organi[sz]ations?|firms?|business(?:es)?|entit(?:y|ies)|brands?|restaurants?|"
                r"hotels?|resorts?|propert(?:y|ies)|employer)\b")
#   a warehouse or the like at the end, with its owner said ("any of its plants") or bare ("any Linde store or
#   distribution center", "this hotel or casino"), never "a warehouse nearby" or "its warehouse operator Praxair"
_ITS_SITE = (r"(?:(?:distribution|fulfillment) cent(?:er|re)s?|warehouses?|plants?|clubs?|casinos?|clinics?|"
             r"hospitals?)\b")
# The rest of its name before the "or" ("Linde Gas and Equipment Inc or ..."), never words of the question's own
_REST_OF_ITS_NAME = (r"(?: (?!(?:or|and|as|in|at|on|by|for|with|within|full|part|now|today|currently|presently|either|"
                     r"working|who|if|do|does|are|is|have|has|yes|no|policy|employees?|staff|please|note|required)\b)"
                     r"[a-z0-9]+){0,4}?")
# What may follow this employer's name and names nobody, taken out before the "or"s after it are read: who counts as a
# relative ("including spouse, parents or in-laws", "or a significant other"), how they're related ("by blood or by
# marriage"), or whom they'd supervise. Only whole, up to the end or an "or" ("... or a sibling at Praxair" stays), and
# never a conflict of interest, which "no relatives here" says nothing of
_KIN = (r"(?:(?:(?:a|an|any|your|other|immediate|close|personal) )*(?:spouses?|husbands?|wife|wives|"
        r"significant others?|(?:domestic|life) partners?|parents?|mothers?|fathers?|child(?:ren)?|sons?|daughters?|"
        r"step ?(?:parents?|child(?:ren)?|relatives?)|grand ?(?:parents?|child(?:ren)?)|siblings?|brothers?|sisters?|"
        r"aunts?|uncles?|cousins?|nieces?|nephews?|in laws?|relatives?|family members?|friends?)\b)")
_BOND = r"(?:blood|birth|marriage|adoption)\b"
_NAMES_NOBODY = re.compile(
    rf"(?:(?: or)? (?:including|such as)(?: (?:(?:or|and) )*(?:{_KIN}|(?:your )?partners?\b))+|"
    rf"(?: (?:or|and)(?: or)? {_KIN})+|"
    rf"(?: either)? (?:by|through) {_BOND}(?:(?: (?:or|and))?(?: (?:by|through))? {_BOND})*|"
    r" (?:that|whom?)(?: (?:you|would|will|may|might|could|be|directly|indirectly|either|or|and|to|by|"
    r"supervis(?:e|ed|ing)|manag(?:e|ed|ing)|reports?|reporting)\b)+)(?=$| (?:or|and)\b)")


def _background(key: str, *, unless: str | None = None) -> Getter:
    """A recurring yes/no question about the person's past or plans (background.<key>, which
    setup asks once). A "no" answers it however it's worded and whatever time it covers ("in
    the past 5 years", "on or after January 28, 2008"); a "yes" needs details only the person
    has, so the question is theirs. `unless`: words that make it another question."""
    def g(prof: Profile, job: dict, label: str = "") -> Any:
        asked = norm(label)
        if unless and re.search(unless, asked):
            return None
        return "No" if _said_no(prof, key) else None

    g.reads_question = True  # type: ignore[attr-defined]
    return g


_RESTRICTIVE_SAID = _background("restrictive_agreement", unless=r"\b(willing|sign|agree to|competitors?)\b")
# A confidentiality agreement, which most people have signed and the profile's "no" (an agreement that limits where they
# work) says nothing of, and the words that say the agreement asked about limits the person's work
_CONFIDENTIALITY = re.compile(r"\b(?:non ?disclosure|confidentiality|nda|trade secrets?)\b")
# Somebody else's agreement ("your spouse's non-compete"), never "the Linde family of companies" or a business partner
_ANOTHERS_AGREEMENT = re.compile(r"\b(?:spous\w*|husband|wife|fianc\w*|(?:domestic|life|your) partner|"
                                 r"famil(?:y|ies)(?! of\b)|household|relatives?)\b")
# (never what it limits the telling, the keeping or the use of: "...prevents you from discussing your work",
# "...restricts the use of trade secrets in your work", "...from taking files from a job"; nor "will not affect your
# ..."), and only in a sentence that names the agreement (_BINDS): "Answering yes will not automatically affect your
# candidacy" is about the answer. The common question non_compete (data/question_bank.yaml) has the same words, and
# _ANOTHERS_AGREEMENT's
_LIMITS_THE_WORK = re.compile(
    r"(?<!not )(?<!n t )\b(?:impact|interfere|impede|restrict(?!ive\b)|limit(?!ed to\b)|prevent|prohibit|affect|"
    r"preclude|hinder|impair|conflict(?=(?:s|ed|ing)? with\b)|bar(?=(?:s|red|ring)? (?:you|your|employment)\b)|"
    # (the job by itself right after the verb: "...that would impact this role", "...restrict you in this position")
    r"keep(?=(?:s|ing)? you from\b))\w*\b(?:(?: with)?(?: you (?:in|for|from))? (?:this|the) (?:position|role|job)\b|"
    r"(?:(?!\b(?:disclos|discuss|shar(?:e|ing)|reveal|divulg|say|tell|talk|speak|us(?:e|ing)\b|communicat|publish|"
    r"posting\b|files?\b|documents?\b|information\b|secrets?\b))[^.?!]){0,80}?\b"
    r"(?:your (?:ability|eligibility|employment|work|job|role|candidacy|duties|performance|activities)\b|"
    r"you (?:from )?(?:being )?(?:work|perform|join|accept|start|provid|employed|hired|fulfil)\w*|"
    r"you from (?:doing|taking|assuming) (?:on )?(?:this|the|an?|any|another) (?:job|position|role)\b"
    r"(?! (?:file|document|information|secret))|(?:performance|duties) of (?:the|this) (?:position|role|job)\b|"
    r"(?:employment|work) (?:with|for|at|here)\b))")


# What binds a person, by the names that are no other thing's
_BINDS = re.compile(r"\bnon ?(?:compet|solicit)\w*|\brestrictive covenant")
# Where a sentence ends (never inside "e.g.," or "3.5")
_SENTENCES_END = re.compile(r"[?!]|\.(?=\s|$|[A-Z(])")


def _restrictive(prof: Profile, job: dict, label: str = "") -> Any:
    """Bound by a non-compete or the like: "No" as the background says, never where a competitor is named (the profile
    says nothing of who is one), nor where a confidentiality agreement is asked about and no sentence says that a
    non-compete or the like limits the work, nor of somebody else's agreement."""
    asked = norm(label)
    if _ANOTHERS_AGREEMENT.search(asked):
        return None
    if _CONFIDENTIALITY.search(asked) and not any(
            _BINDS.search(said) and _LIMITS_THE_WORK.search(said) for said in map(norm, _SENTENCES_END.split(label))):
        return None
    return _RESTRICTIVE_SAID(prof, job, label)  # type: ignore[call-arg]


_restrictive.reads_question = True  # type: ignore[attr-defined]


def _and_somebody_else(label: str, company: str, names: str, ours: str) -> bool:
    """Does a relatives question name somebody else beside this employer ("at Linde or another company", "by Linde or by
    Praxair", "Linde/Praxair", "for Linde contractors")? `names`: the employer's names, `ours`: those and what else says
    it, as patterns for norm()'s words. Whatever an "or" goes on to counts, unless it's known to name nobody else."""
    # (its own name's words: "... of Central and Northern Arizona", a "Distributors" in it)
    own = set(norm(company).split()) - {"the", "a", "an", "of", "or", "by", "for", "at", "with", "in"}
    names = rf"{re.escape(norm(company)) or '(?!)'}|{names}"
    whose = r"(?:(?:any|one|some|all|an?|other|another|of) )*"
    its = rf"(?:its|our|their|the|this|these|(?:{names})(?: s)?)"
    nobody = (rf"{_NOBODY_ELSE}|(?:(?:by|for|at|with|in|of|within) )?(?:{whose}(?:{its} (?:other )?)?{_ITS_PLACE}|"
              rf"(?:{whose}{its} (?:other )?)?{_ITS_COMPANY}|"
              rf"(?:{whose}(?!the ){its} (?:other )?|(?:the )?){_ITS_SITE}(?=$| (?:or|and)\b)|"
              rf"{ours}(?!(?: s)? (?:[a-z]+ )?{_AROUND_IT}))")
    around = rf"(?:(?!(?:as|and|or|{_ITS_PLACE})\b)[a-z]+ ){{0,3}}?({_AROUND_IT})"

    def another(rest: str) -> bool:  # (`rest`: what follows an "or", or this employer's name)
        who = re.match(around, rest)
        return bool(who and who[1] not in own or rest.split(" ")[0] not in own and not re.match(nobody, rest))
    # (an "&" is a name's own; a slash, and a comma in a list of names, is the "or" it stands for: "Linde, Praxair or
    # Airgas", never "Linde, Inc.")
    said = re.sub(r"\band\s*/\s*or\b", "or", label.replace("&", " "), flags=re.I)
    said = re.sub(r"\s*/\s*(?:or\b)?|,(?!\s+(?:Inc|LLC|Ltd|Corp|Co|LP|LLP|PLC)\b)(?=\s+[A-Z][^?.;]*\b(?i:or|and)\b)",
                  " or ", said)
    for part in re.split(r"[?;!)]|\((?!\s*(?:or|and)\b)|\.\s+(?=[A-Z])", said):
        asked = norm(part)
        for m in re.finditer(rf"\b(?:by|for|at|with|of) {ours}", asked):
            rest = after = _NAMES_NOBODY.sub("", asked[m.end():])
            if (who := re.match(rf"(?: s)?(?: (?:authori[sz]ed|independent|approved|certified|licensed|third party))? "
                                rf"({_AROUND_IT})", rest)) and who[1] not in own:
                return True
            while joined := re.match(rf"{_REST_OF_ITS_NAME} (?:and|or)(?: or)? ", rest):
                rest = rest[joined.end():]
                if another(rest):
                    return True
                if re.match(_NOBODY_ELSE, rest):
                    break  # (a further question's own words from here on)
                rest = re.sub(rf"^(?:{nobody}|[a-z0-9]+)", "", rest)
            # (past other words: "Linde in any capacity or for the union", "... full time or at another company")
            further = (rf"\b(?:or|and) (?:(?:by|for|at) |(?=(?:another|any other) (?:[a-z]+ )?{_ITS_COMPANY}|"
                       r"elsewhere\b))")
            if any(another(after[o.end():]) for o in re.finditer(further, after)):
                return True
    return False


# (the person's own work there beside a relative's: "Have you or a relative ever worked at ...?")
_THEIR_OWN_WORK = re.compile(
    r"\byou (?:(?:ever|previously|formerly|currently|presently|now) )*"
    r"(?:(?:or|and) (?:(?!(?:have|has|had|know|related|live|who|that)\b)[a-z]+ ){1,12}?)?"
    r"(?:(?:ever|previously|formerly|currently|presently|now) )*(?:been )?(?:work(?:ed|ing)?|employed)\b")


def _relatives(prof: Profile, job: dict, label: str = "") -> Any:
    """"Do you have any friends or relatives currently employed by <the employer>?" Never one
    about another organization ("an immediate family member of a partner at <a firm>") or a
    government official; nor one that takes in another business (a competitor, a supplier, a customer, an auditor) or
    an acquaintance, who is neither a relative nor a friend; nor one where any "work for" or "employed by" names
    someone else, though another part names this employer (_WORKS_FOR), or names somebody else beside it
    (_and_somebody_else)."""
    asked = norm(label)
    company = re.sub(r"^\s*the\s+", "", str(job.get("company") or ""), flags=re.I)  # ("The Venetian": "venetian")
    names = "|".join(re.escape(n) for n in _employer_names({"company": company}))
    if re.search(r"government|official|public office|politic", asked) or _ANOTHER_BUSINESS.search(asked) \
            or _BINDS.search(asked):
        return None  # (nor "Would your spouse's non-compete prevent you from working here?")
    ours = (rf"(?:(?:any|one) of )?(?:(?:(?:the|an?|any) )?(?:{names or '(?!)'})\b|(?:us|our)\b|(?:this|the) "
            rf"(?:company|organi[sz]ation|firm|business|employer|location|facility|store|site)\b|"
            rf"this (?!{_NOT_THIS_ONE}\b)[a-z]+\b)")
    if any(not re.match(ours, asked[m.end():]) for m in _WORKS_FOR.finditer(asked)) \
            or _and_somebody_else(label, company, names or "(?!)", ours):
        return None
    named = _ELSEWHERE.search(asked)
    if named and not (names and re.search(rf"\b(at|by|of|with|for) (the )?(?:{names})\b", asked)):
        return None
    if _THEIR_OWN_WORK.search(asked) and _worked_here(prof, job) != "No":
        return None  # ("Have you or a relative ever worked at Linde?", of someone who did)
    return "No" if _said_no(prof, "relatives_at_employer") else None


def _no_relatives_named(prof: Profile, job: dict, label: str = "") -> Any:
    """Two employers' own text areas (UCT's, Desert Financial's): "Do you have any relatives currently employed ... at
    <them>? If so, please provide their name ..." and "... disclose whether you have any immediate family members
    currently employed within our organization, along with their names." "No" alone, where the background says so;
    a name is the person's to give."""
    names = "|".join(re.escape(n) for n in _employer_names(job))
    asked = norm(clean_label(label))
    whole = (rf"do you have any relatives currently employed (?:whether full time temporary or a contractor )?at "
             rf"(?:{names or '(?!)'}) if so please provide their name and your relationship to the employee",
             r"(?:to ensure compliance with our company policies )?please disclose whether you have any immediate "
             r"family members currently employed within our organization along with their names")
    if not any(re.fullmatch(pattern, asked) for pattern in whole):
        return _NOT_ASKED
    return "No" if _said_no(prof, "relatives_at_employer") else None


def _government(prof: Profile, job: dict, label: str = "") -> Any:
    """A government employee now or lately (federal, state or local; the military counted in
    some): "No" only where the profile says neither. Never where the profile's history says the person worked for the
    federal government (history.us_government_employee), or served in the U.S. military where the question counts it:
    the background's "no" is for the last 5 years, and its "ever" isn't it (the review of 0.3.227); a question about
    now or lately alone ("Are you currently a state or local government employee?", "...in the last 5 years?") is
    still the background's (the second review's), never one that asks "ever" too ("Are you now or have you ever been
    employed by the federal government?", "...former or current...?": the third review's). Never one about a
    contractor too ("...a government employee or contractor?"), which the background doesn't say (the fifth
    review's)."""
    asked = norm(label)
    if re.search(r"\b(military|armed forces|uniformed)\b", asked) \
            and (not _said_no(prof, "military") or _served_us_military(prof)):
        return None
    if re.search(r"\bcontractors?\b", asked):
        return None
    if _fact(prof, "history.us_government_employee") and not _now_or_lately(asked):
        return None
    return "No" if _said_no(prof, "government_employee") else None


_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "twelve": 12, "eighteen": 18,
                 "twenty four": 24, "thirty six": 36}
# ...in the last N years or months
_WINDOW = re.compile(r"\b(?:in|within|during|over) the (?:last|past) (\d+|" + "|".join(_NUMBER_WORDS)
                     + r") (years?|months?)\b")
# ...and what makes it about another time too: a second question after "or" ("..., or have you been ...?", "...or were
# you once ...?", "...or before that?", "..., or are you ...?"), another tense, "ever", "former", "at any time"
_OTHER_TIME = re.compile(r"\bor (?:(?:\w+ ){0,2}(?:have|had|were|was|did|been)|are you|is (?:this|it)|before|once|"
                         r"previously|formerly|in the past|at some point)\b|\b(?:had you|were you|once|before|"
                         r"at some point|ever|former\w*|previous\w*|prior|at any time|first time|will|"
                         # (a federal job that ended in retirement, which the profile doesn't say: the fifth review)
                         r"retire\w*|annuitant\w*|separated)\b|"
                         r"\bin the past\b(?! (?:\d+|" + "|".join(_NUMBER_WORDS) + r") )")


# How long ago a question about working here asks of (on norm()'s text): "in the past 12 months", "within the last two
# years", "in the last year", "since 2020", "at any time during 2024", "currently"
_UNITS = {"day": 1, "days": 1, "week": 7, "weeks": 7, "month": 30.44, "months": 30.44, "year": 365.25, "years": 365.25}
_COUNT = "(\\d+|" + "|".join(_NUMBER_WORDS) + ")"
_LAST = re.compile(r"\b(?:in|within|during|over|for) the (?:last|past|previous|prior) (?:" + _COUNT
                   + r" )?(days?|weeks?|months?|years?)\b|\b(?:in|within) " + _COUNT
                   + r" (days?|weeks?|months?|years?)\b|\b(?:last|past) " + _COUNT
                   + r" (days?|weeks?|months?|years?)\b")
_SINCE = re.compile(r"\b(?:since|after) (?:(?:january|february|march|april|may|june|july|august|september|"
                    r"october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec) (?:\d{1,2} )?)?"
                    r"((?:19|20)\d{2})\b")
_DURING = re.compile(r"\b(?:during|in) ((?:19|20)\d{2})\b")
_NOW_ASKED = re.compile(r"\b(currently|presently|right now|at present|at this time)\b")


def _now_or_lately(asked: str) -> bool:
    """A question (norm()'s) unmistakably about now or a window of 5 years or less, which the background's
    government_employee ("now or in the last 5 years") answers: "currently", "presently" or "now", or "in the last N
    years" (N up to 5, or months up to 60); and nothing about another time ("or have you been ...", "were you",
    "once", "before", "at some point", "in the past" with no number, "ever", "former", "previous", "prior", "at any
    time"), nor "have you" but with that window. An allowed shape, never a list of what may not be said (the fourth
    review of 0.3.227: "Are you currently or have you been employed by the federal government?" was "now")."""
    window = _WINDOW.search(asked)
    if window:
        count = window.group(1)
        n = int(count) if count.isdigit() else _NUMBER_WORDS[count]
        if n > (5 if window.group(2).startswith("year") else 60):
            window = None
    now = re.search(r"\b(?:currently|presently|now)\b", asked)
    if not (now or window) or _OTHER_TIME.search(asked):
        return False
    return not re.search(r"\bhave you\b", asked) or bool(window)


_DOD_SAID = _background("defense_department")


def _dod_employee(prof: Profile, job: dict, label: str = "") -> Any:
    """The background's Department of Defense employment ("no" answers any wording of it), but where the question
    counts military service in it ("...(military or civilian)?", "...including military service?", "...uniformed
    service members?"), only for someone the profile says never served (_served_us_military: the second review of
    0.3.227 found a veteran's No). Never for one it says served, who was the DoD's, whenever it asks about (one on
    active duty is now: the third review's); nor where it asks about a contractor too ("...a current DoD employee or
    contractor?"), which the background doesn't say."""
    asked = norm(label)
    served = _served_us_military(prof)
    if served or re.search(r"\bcontractors?\b", asked) \
            or re.search(r"\b(?:military|uniformed|service members?|armed forces|servicemembers?)\b", asked) \
            and served is not False:
        return None
    return _DOD_SAID(prof, job, label)  # type: ignore[call-arg]


_MILITARY_SAID = _background("military", unless=r"\b(spouse|family|parent|relative)\b")


# The Section 4212 notice's own two endings (Linde's, Sysco's), as norm() writes them: whether the person serves or has
# served in the U.S. armed forces, a voluntary self-identification beside the protected veterans'
_FORCES_DISCLOSED = re.compile(
    r"\bsection 4212\b.*\b(?:i am either currently serving or have served|"
    r"are you currently serving or have you served) in the armed forces of the united states(?: of america)?"
    r"(?: including (?:the )?reserves and (?:the )?national guard)?$")


def _military(prof: Profile, job: dict, label: str = "") -> Any:
    """The background's military service ("no" answers any wording of it), never where the profile's history says
    the person served in the U.S. military (history.us_military). The Section 4212 notice's question is the one about
    the U.S. forces: declined where the veteran question is (eeo.veteran), else as the history says."""
    asked = norm(label)
    if _FORCES_DISCLOSED.search(asked) and not re.search(r"\b(spouse|family|parent|relative)\b", asked):
        if is_decline(prof.get("eeo.veteran")):
            return prof.get("eeo.veteran")
        return {True: "Yes", False: "No"}.get(_served_us_military(prof))  # type: ignore[arg-type]
    return None if _served_us_military(prof) else _MILITARY_SAID(prof, job, label)  # type: ignore[call-arg]


def _fact(prof: Profile, path: str) -> bool | None:
    """A yes or no the profile writes as true or false (or as "Yes" or "No")."""
    value = prof.get(path)
    return value if isinstance(value, bool) else polarity(value) if isinstance(value, str) and value.strip() else None


def _served_us_military(prof: Profile) -> bool | None:
    """Whether the person ever served in the U.S. armed forces (any branch or capacity): the profile's
    history.us_military, else No where background.military says they never served in any armed forces. Never from
    the voluntary self-identification of a veteran, which is for that form alone, not a screening answer (the
    coordinator's call on the review of 0.3.227)."""
    said = _fact(prof, "history.us_military")
    if said is not None:
        return said
    return False if _said_no(prof, "military") else None


# The U.S. federal government, and the U.S. armed forces, as a question names them (on norm()'s text)
_FEDERAL = (r"(?:the )?(?:(?:u s|us|united states)(?: federal)? government|federal government|(?:a |any )?(?:u s |us |"
            r"united states )?federal (?:government )?(?:agency|agencies|department|departments))")
_BRANCHES = (r"(?: (?:executive|judicial|legislative|or|and|agencies|agency|branches|branch|departments?|of|its|any|"
             r"civilian))*")
# ...and in what capacity: any, or "including" only what the profile's history counts (a Special Government Employee,
# an IPA assignment, an intern, the Guard and the Reserves: never a national laboratory, a grant, a volunteer, ROTC or
# the Public Health Service, which it may not: the review of 0.3.227); or "excluding military service"
_COUNTED = (r"(?:as|an?|the|or|and|in|any|other|special government employees?|intergovernmental personnel act "
            r"employ\w*|ipa(?: assignments?)?|intern(?:s|ships?)?|similar capacity|national guard|reserves?|"
            r"active duty)")
_ANY_CAPACITY = (r"(?: as an? (?:civilian|civilian employee|employee))?(?: in any (?:capacity|branch|role|position))?"
                 rf"(?: (?:including|incl)(?: {_COUNTED})+)?(?: (?:excluding|other than|not including) (?:the )?"
                 r"military(?: service)?)?")
_WORKED_FOR_IT = (r"(?:(?:worked|work) (?:for|in)|been (?:employed|hired) by|been an? (?:civilian )?employee of|been "
                  r"employed (?:with|in))")
_US_FORCES = r"(?:u s|us|united states) (?:military|armed forces|armed services)"
# (served in it, never "worked for" or "with" it: a civilian at the Army, a contractor beside it, the review of 0.3.227)
_SERVED_IN_IT = (r"(?:(?:served|serve|been) (?:in|with)|served for) (?:the )?(?:(?:u s|us|united states) )?(?:military|"
                 r"armed forces|armed services)")
_SERVICE_ASKED = {
    "both": re.compile(rf"^(?:have|had) you (?:ever )?(?:previously )?{_WORKED_FOR_IT} {_FEDERAL}{_BRANCHES}"
                       rf"{_ANY_CAPACITY} or (?:have you )?(?:ever )?{_SERVED_IN_IT}{_ANY_CAPACITY}$|"
                       rf"^(?:(?:have|had) you |did you )(?:ever )?(?:previously )?{_SERVED_IN_IT}{_ANY_CAPACITY} or "
                       rf"(?:have you )?(?:ever )?{_WORKED_FOR_IT} {_FEDERAL}{_BRANCHES}{_ANY_CAPACITY}$"),
    "federal": re.compile(rf"^(?:have|had) you (?:ever )?(?:previously )?{_WORKED_FOR_IT} {_FEDERAL}{_BRANCHES}"
                          rf"{_ANY_CAPACITY}$|^were you (?:ever )?(?:previously )?(?:employed by|an? (?:civilian )?"
                          rf"employee of) {_FEDERAL}{_BRANCHES}{_ANY_CAPACITY}$|^(?:have you (?:ever )?been|are you "
                          r"(?:a |an )?(?:current or former|former or current)) (?:a |an )?(?:u s |us |united states )?"
                          r"federal (?:government )?(?:civilian )?employee$"),
    "military": re.compile(rf"^(?:(?:have|had) you |did you )(?:ever )?(?:previously )?{_SERVED_IN_IT}{_ANY_CAPACITY}$|"
                           r"^are you (?:a |an )?(?:current or former|former or current) member of (?:the )?"
                           r"(?:(?:u s|us|united states) )?(?:military|armed forces|armed services)$|"
                           r"^(?:do you have|have you had) (?:any )?(?:prior |previous )?(?:(?:u s|us|united states) )?"
                           r"(?:military|armed forces) service$"),
    # "worked for the military": a service member did, and a civilian at it may have (the person's to say)
    "worked_military": re.compile(r"^(?:have|had|were) you (?:ever )?(?:previously )?(?:worked|been employed|employed) "
                                  r"(?:for|by) (?:the )?(?:(?:u s|us|united states) )?(?:military|armed forces|armed "
                                  r"services)(?: as an? civilian(?: employee)?)?$"),
}
# What makes it another question: a government that isn't the federal one, someone else, a time it covers (the
# background's government_employee answers "in the last 5 years"), a contractor's work, or a detail of the service
_SERVICE_NOT_OURS = re.compile(r"\b(?:state|local|county|city|municipal|tribal|foreign|other country|another country|"
                               r"contractors?|subcontractors?|vendors?|consultants?|spouse|relatives?|family|parents?|"
                               r"friends?|household|currently|presently|now|last|past|within|since|years?|months?|"
                               r"dates?|when|which|what|how|discharg\w*|honorabl\w*|disab\w*|veterans?|only)\b")
# ...and after it, only what asks for the details a Yes needs ("If yes, you must complete the sub-questions below",
# "If yes, please list branch and dates of service"), never a condition ("...unless you served only in the Reserves")
_DETAIL = r"(?:agenc\w+|branch\w*|dates?|details|service|employment|positions?|titles?)"
_IF_YES_DETAILS = re.compile(r"^if (?:yes|so)(?: (?:you (?:must|will need to|should)|please))? "
                             r"(?:(?:complete|answer|fill (?:in|out)) (?:the |all )?(?:sub ?questions?|questions?|"
                             r"sections?|fields?|form)|explain|describe|provide (?:the )?(?:details|more information)|"
                             rf"list (?:the |your )?{_DETAIL}(?: (?:and|of|or) (?:the |your )?{_DETAIL})*)(?: below)?$")


def _us_service_asked(raw_label: str) -> tuple[str, bool] | None:
    """Which U.S. service the label asks about, and only that: ("both", ...) for "...worked for the U.S. Government
    ... or served in the U.S. Military in any capacity" (NNSS's question 4), ("federal", civilian named) for "Have you
    ever been employed by the federal government?" or "Are you a current or former federal employee?", ("military",
    U.S. named) for "Have you served in the U.S. Armed Forces?", ("worked_military", civilian named) for "Have you
    ever worked for the U.S. military?"; None for anything else (_SERVICE_NOT_OURS, or after it anything but what asks
    for a Yes's details)."""
    text = re.sub(r"\s+", " ", re.sub(r"\(required\)|\*", " ", raw_label or "", flags=re.I)).strip()
    text = re.sub(rf"^{_NUMBERING}\s*", "", _undotted(text), flags=re.I)
    said = [s for s in re.findall(r"[^.?!;]+[.?!;]*", text) if re.search(r"\w", s)]
    if not said or any(not (_IF_YES_DETAILS.match(norm(s)) or _SAYS_NO_MORE.match(s.strip().lstrip("([").strip()))
                       for s in said[1:]):
        return None
    # (TJX's opening asks it ever: "currently or" adds no one a No would be wrong for)
    asked = re.sub(r"^(?:please )?indicate if you (?:currently or )?have ever served in ", "have you ever served in ",
                   norm(said[0]))
    if _SERVICE_NOT_OURS.search(asked):
        return None
    civilian = r"\bcivilian\b|\b(?:excluding|other than|not including) (?:the )?military\b"
    for which, pattern in _SERVICE_ASKED.items():
        if pattern.match(asked):
            return which, bool(re.search(rf"\b{_US_FORCES}\b" if which == "military" else civilian, asked))
    return None


def _us_service(prof: Profile, job: dict, label: str = "") -> Any:
    """U.S. federal or military service, ever, as the profile's history says it (history.us_government_employee: worked
    for the U.S. federal government as a civilian, in any capacity; _served_us_military; setup asks both: the owner's
    call, Oct 21). Asked together: Yes where either was so, No where neither was. Federal employment alone: Yes where
    the profile says so, No where it says not and the person never served either (a service member is the federal
    government's too), unless the question says civilian. The U.S. military alone: Yes or No as the profile says; the
    military unnamed: Yes where they served in the U.S.'s, No only where they never served in any armed forces.
    Worked for the military: Yes where they served, No where they neither served nor worked for the federal government
    (as a civilian: No where they never worked for it). Else the person's; and a question its words matched that asks
    anything else is the next rule's (_NOT_ASKED)."""
    asked = _us_service_asked(label)
    if asked is None:
        return _NOT_ASKED
    which, flag = asked
    federal, military = _fact(prof, "history.us_government_employee"), _served_us_military(prof)
    if which == "both":
        return "Yes" if federal or military else "No" if federal is False and military is False else None
    if which == "federal":
        return "Yes" if federal else "No" if federal is False and (flag or military is False) else None
    if which == "worked_military":
        if flag:
            return "No" if federal is False else None
        return "Yes" if military else "No" if federal is False and military is False else None
    if military:
        return "Yes"
    return "No" if (military is False if flag else _said_no(prof, "military")) else None


# A plan "If hired, do you intend to" lists: another job or a business of the person's own, a seat on a board
_PLAN_CHOICE = re.compile(r"secondary|outside|second job|other (employment|business|job|work)|business activit|"
                          r"business of (your|my) own|own (a |your |my )?business|self employ|moonlight|freelanc|"
                          r"board of (directors|advisors|trustees)|\bboard (member|seat)|\bon (a|the|any) board\b|"
                          r"governing body|\b(director|officer) of\b")
# ...its choice of none of them: "Neither", "None of the above", "Not applicable", "No, I do not intend to do either"
_PLANS_NONE = re.compile(r"^(no )?(neither|none)( of (the|these)( above| options)?)?\b|^n a$|^not applicable\b|"
                         r"^(no )?i (do not|don t|dont) (intend|plan) to (do )?(either|any|neither)\b")
# ...and its choice of them all: "Both", "All of the above"
_PLANS_ALL = re.compile(r"^(both|all)( of (the|these|them))?( above)?$")
# A list's question that asks what the person will do once hired, not what they do now
_ONCE_HIRED = re.compile(r"\b(intend|plan|plans|if hired|if (you are )?(offered|employed|selected)|upon (hire|hiring|"
                       r"employment)|will you|would you)\b")


def _plans_none(field: dict, prof: Profile) -> Any:
    """"If hired, do you intend to (select all that apply): keep another job or business / sit on
    a board / Neither": its "Neither" where the profile says no to both (background.outside_work and
    background.board_member, setup's background questions). Its choices tell the question, as it reads
    them: one none of them, the rest plans (and their "Both"). A group of boxes to tick gets its "Neither"
    ticked; a list (a Workday prompt, a select, radios: the owner's note 45, Oct 20, where the profile's two
    no's were never given) gets it picked, where its question asks what they'll do once hired (not what they
    do now). None where the profile doesn't say no to both (a yes, or nothing said), or a choice is any other."""
    if field.get("kind") != "checkbox_group" and not _ONCE_HIRED.search(norm(clean_label(field.get("label") or ""))):
        return None
    options = [o for o in field.get("options") or [] if not is_empty_value(o)]
    neither = [o for o in options if _PLANS_NONE.search(norm(o))]
    plans = [o for o in options if o not in neither and _PLAN_CHOICE.search(norm(o))]
    both = [o for o in options if _PLANS_ALL.match(norm(o))]
    if not plans or len(neither) != 1 or len(plans) + len(neither) + len(both) != len(options):
        return None
    if not (_said_no(prof, "outside_work") and _said_no(prof, "board_member")):
        return None
    return [neither[0]] if field.get("kind") == "checkbox_group" else neither[0]


# A choice that says the person isn't one of the employer's staff, and nothing more: "I am not a current Desert
# Financial employee" beside the Yes and No of "Have you notified your leader of your application? (internal candidates
# only)" (Desert Financial's UKG Pro, run 56), "I am an external candidate". Never one that says more ("...or former",
# "...and not related to any employee"), nor a new applicant's (whether they applied before isn't the profile's)
_NOT_STAFF = re.compile(r"^(?:(?:n a|not applicable|no) )?(?:i am |i m )?(?:not (?:a |"
                        r"an )?current (?P<who>(?:\w+ ){0,4}?)"
                        r"(?:employee|associate|team member|staff member)(?: (?:of|at|"
                        r"with) (?:the )?(?P<of>(?:\w+ ){0,5}\w+))?|(?:an )?external (?:candidate|applicant))$")
_SAYS_MORE = re.compile(r"\b(?:or|and|nor|former\w*|previous\w*|past|prior|ever|been|relat\w*|famil\w*|last|within)\b")
# a question only for the employer's own staff ("(internal candidates only)", "Current employees only: ...")
_STAFF_ONLY = re.compile(r"\binternal (?:candidates?|applicants?|employees?|only)\b|"
                         r"\bcurrent (?:employees?|associates?|"
                         r"team members?) only\b|\b(?:if|for) (?:you are )?(?:an? )?(?:current|internal) (?:employee|"
                         r"associate|team member|candidate|applicant)s?\b")


def _not_staff_choice(field: dict, prof: Profile, job: dict) -> str | None:
    """A question only for the employer's own staff (_STAFF_ONLY), answered with its one choice that says the person
    isn't on that staff and nothing more (_NOT_STAFF), naming no employer or this one alone, as a Create Account's
    "new candidate, not a current employee" box is ticked (pipeline._new_candidate_boxes): where the profile says
    where the person works and has never had this employer there (a job there with no end may be one they have now,
    and "former" is theirs to say)."""
    company = norm(job.get("company"))
    if not company or not _STAFF_ONLY.search(norm(field.get("label"))):
        return None
    entries = [e for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
    if not (entries or prof.get("experience.current_company")):
        return None  # (a profile that says nothing of their work says nothing of this either)
    known = ([norm(e.get("company")) for e in entries]
             + [norm(c) for c in _listed(prof.get("history.previous_employers"))])
    known.append(norm(prof.get("experience.current_company")))
    known += [norm(c) for c in _placements(prof) or []]
    if any(_may_be_employer(c, company) for c in known if c) or _may_be_placed(prof, str(job.get("company") or "")):
        return None  # (one that may be this employer: "not staff" is the person's to say)
    fits = []
    for o in field.get("options") or []:
        said = norm(o)
        m = _NOT_STAFF.fullmatch(said)
        if not m or _SAYS_MORE.search(said):
            continue
        named = [n.strip() for n in (m.group("who"), m.group("of")) if n and n.strip()]
        if any(_may_be_employer(c, n) for c in known if c for n in named):
            return None  # ("not a current Grand Canyon University employee" from someone at GCU: the person's to say)
        if all(_may_be_employer(n, company) for n in named):
            fits.append(o)
    return fits[0] if len(fits) == 1 else None


# "Have you ever worked for any of the following companies?" among those companies and one choice that says none
# (NNSS's question 7, run 148: "...worked for the NNSS, NNSA, Mission Support and Test Services, LLC or its parent
# companies or predecessors (e.g. Honeywell International Inc., ...) ...?" among Amentum, HII Nuclear, ..., N/A)
# (worked for or at them, or employed by them: never "worked with" them, which is tools, chemicals or customers, nor
# as a contractor or an intern, which the profile's employers don't say: the reviews of 0.3.227)
_WORKED_FOR_ASKED = re.compile(r"\bhave you (?:ever )?(?:previously |formerly )?(?:worked (?:for|at)|been "
                               r"(?:employed|hired) (?:by|at|with)|been an? employee (?:of|at|with|for))\b")
# ...the organizations below, by a word that says they're organizations (never "any of the following" alone: equipment,
# software, sites), or by naming them where it asks who the person worked for or was employed by (never "worked at"
# places it names)
_LISTED_BELOW = re.compile(r"\b(?:(?:any|one|either) of )?(?:the following|these|those|the below) (?:companies|"
                           r"employers|organi[sz]ations|entities|firms|agencies|contractors)\b")
_WORKED_FOR_NAMED = re.compile(r"\bhave you (?:ever )?(?:previously |formerly )?(?:worked for|been (?:employed|hired) "
                               r"by|been an? employee (?:of|for))\b")
# ...and around them nothing but these words: never a time ("in the past 2 years", "since 2020") nor a role ("as a
# contractor", "on a government contract"), which the profile's employers don't say (the second review of 0.3.227)
_LIST_WORDS = frozenset(
    "the a an or and any of its their these those following below companies company employers employer organizations "
    "organisations organization organisation entities entity firms firm agencies agency contractors parent parents "
    "predecessor predecessors successor successors affiliate affiliates affiliated subsidiary subsidiaries sister "
    "related e g eg etc such as including others other select all that apply check one please inc llc corp "
    "corporation co ltd group which".split())
_NONE_OF_THEM = re.compile(r"n a|na|none|not applicable|neither|none of (?:the above|these|them|the following)(?: "
                           r"(?:companies|employers|organi[sz]ations|entities|agencies))?|i have not worked for any of "
                           r"(?:these|them|the above)(?: (?:companies|employers|organi[sz]ations|entities|agencies))?")
# a choice that is no organization's name: a yes or no, "Other", a sentence about working there
_NOT_A_NAME = re.compile(r"\b(?:yes|no|not|never|other|currently|previously|formerly|employed|worked|work|employee|"
                         r"contractor|intern)\b")


def _says_only_the_list(label: str, asked: re.Match[str], orgs: list[str], job: dict) -> bool:
    """Whether the question (norm()'s) says no more than who the person worked for among its choices: before it only
    its numbering, and after it only the choices' names (and the employer applied to's), the organizations' words and
    their families' (_LIST_WORDS); never a time or a role."""
    if not re.fullmatch(r"(?:q?\d+[a-z]? )?", label[:asked.start()]):
        return False
    company = str(job.get("company") or "")
    names = {norm(o) for o in orgs} | {_employer_key(o) for o in orgs} | {
        norm(re.sub(r"\([^)]*\)", " ", company)), *employer_aliases(company)}
    rest = f" {label[asked.end():]} "
    for name in sorted((n for n in names if n), key=len, reverse=True):
        rest = re.sub(rf"(?<= ){re.escape(name)}(?= )", " ", rest)
    return all(word in _LIST_WORDS for word in rest.split())


def _worked_for_listed(field: dict, prof: Profile, job: dict) -> tuple[bool, Any]:
    """"Have you ever worked for any of these?", its choices the organizations it names and one that says none
    (_NONE_OF_THEM), answered from the employers in the profile (previous_employers, work_history and the current
    company, as _previously_employed reads them; the owner's call, Oct 21: what the profile supports is answered) only
    with the one choice an employer of theirs surely is (_same_employer). Never the none: an employer the profile
    names may be one of them by another name (a laboratory and the company that runs it, a city's department, a
    renamed company, a short name), so no profile proves it (the fourth review of 0.3.227); nor where another of
    theirs may be one of them (_may_be_employer), or, in a list that takes several, any other employer of theirs; nor
    where the question asks more than who (_says_only_the_list: "...in the past 2 years?", "...as a contractor?").
    (True, the choice) where it is this question, (True, None) where it's the person's (remembered once they answer);
    (False, None) where the question is another."""
    label = norm(clean_label(_without_notes(field.get("label") or "")))
    options = [o for o in field.get("options") or [] if o and not _PLACEHOLDER_VALUES.match(o.strip())]
    asked = _WORKED_FOR_ASKED.search(label)
    if not asked:
        return False, None
    nones = [o for o in options if _NONE_OF_THEM.fullmatch(norm(o))]
    orgs = [o for o in options if o not in nones]
    if len(nones) != 1 or not orgs or any(_NOT_A_NAME.search(norm(o)) or polarity(o) is not None for o in orgs):
        return False, None
    # (organizations it names: "any of the following companies", or some of its choices in its own words)
    if not (_LISTED_BELOW.search(label)
            or _WORKED_FOR_NAMED.search(label) and any(within_words(_employer_key(o), label) for o in orgs)):
        return False, None
    if not _says_only_the_list(label, asked, orgs, job):
        return True, None
    employers = [norm(c) for c in _listed(prof.get("history.previous_employers"))]
    employers += [norm(e.get("company")) for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
    employers += _current_employers(prof)
    employers = list(dict.fromkeys(c for c in employers if c))
    company = norm(job.get("company"))
    if any(_may_be_employer(c, o) for c in _placements(prof) or [] for o in [*orgs, str(job.get("company") or "")]):
        return True, None  # (a placement at one of them is theirs to say)
    picked: list[str] = []
    others = False
    for c in employers:
        sure = [o for o in orgs if _same_employer(c, o)]
        if len(sure) == 1 and all(o in sure for o in orgs if _may_be_employer(c, o)):
            picked.append(sure[0])
            continue
        if sure or any(_may_be_employer(c, o) for o in orgs) or company and _may_be_employer(c, company):
            return True, None  # (one that may be one of them, or the employer applied to: theirs to say)
        others = True
    picked = list(dict.fromkeys(picked))
    # (a list that takes several: a group of boxes, a multi-select, one whose label says so, a Workday search prompt
    # (its multi-select's shape) or a list box (one over a multi-select carries no flag): the fifth review of 0.3.227)
    several = field.get("kind") in ("checkbox_group", "listbox") or bool(field.get("multiple") or field.get("search")) \
        or bool(re.search(r"\b(?:all|any) (?:that|which) apply\b|\b(?:select|check|choose|mark|tick) all\b|"
                          r"\bone or more\b", label))
    if len(picked) != 1 or several and others:
        # none of theirs surely is one (the none is never the profile's), several are, or, where the list takes
        # several, another employer of theirs may be one by another name: the person's
        return True, None
    if re.search(r"\b(?:formerly|previously|former|past)\b", label) \
            and any(_same_employer(now, picked[0]) for now in _current_employers(prof)):
        return True, None  # ("Have you formerly worked for ...?" of the employer they're at now: theirs to say)
    return True, [picked[0]] if field.get("kind") == "checkbox_group" else picked[0]


def _employee_id(prof: Profile, job: dict) -> str | None:
    """The person's ID at the employer applied to (employee_ids in the profile's history section, by employer, or by a
    short name its entry on the lists gives it), for its "Employee ID (if applicable)" or "please provide your WWID":
    never another employer's, nor one for an employer only a list-updates pack names (pack_added_employer)."""
    company = norm(job.get("company"))
    ids = prof.get("history.employee_ids")
    if not company or not isinstance(ids, dict) or pack_added_employer(job.get("company")):
        return None
    return next((str(value).strip() for name, value in ids.items()
                 if value not in (None, "") and same_employer_as(name, job.get("company"))), None)


def _no_answer(prof: Profile, job: dict) -> None:
    """A question the profile never answers: its rule takes it, and leaves it to the person."""
    return None


def same_employer_as(name: Any, company: Any) -> bool:
    """Is `name` (the employer an answer or an ID was kept for) the employer `company`: the same name, the whole of it
    (_same_employer), or a short name the entry of either on the lists gives it (employer_aliases: "UCT" is Ultra
    Clean Holdings)? Never one name inside another ("Example Fab Services" isn't Example Fab), nor an empty one."""
    a, b = norm(name), norm(company)
    if not (a and b):
        return False
    return _same_employer(a, b) or a in employer_aliases(str(company)) or b in employer_aliases(str(name))


# A box for the person's own ID at an employer (the owner's call, Oct 21: "If something asks for your WWID I'd like it
# to ask"): a WWID or "Worldwide ID" (Intel's), an employee, worker, personnel, associate, staff or team member ID or
# number ("Employee #": _id_label), a badge number; a former or previous one too
_ID_WORDS = (r"(?:employee|worker|personnel|associate|staff|badge|team member) ?(?:id|identification|number|"
             r"no(?! longer))\b|wwid\b|world ?wide (?:employee )?(?:id|identification|number)\b")
_EMPLOYER_ID = re.compile(rf"\b(?:{_ID_WORDS})")  # (in norm()'s words)
_ID_IN_WORDS = re.compile(rf"(?i)\b(?:{_ID_WORDS})")  # (in the label's own, its capitals kept)
# (norm()'s characters: a longer label is a notice, whose question is its clause or sentence that asks: _id_question)
ID_LABEL_MAX = 160
_ASKS_FOR = re.compile(r"(?i)\b(?:provide|enter|give|type|list|include|write|share|fill in|tell us)\b")
# ...never a tax ID ("Employer Identification Number", an "EIN")
_TAX_ID = re.compile(r"\b(?:ein|fein|tin|tax)\b|\bemployer identification\b")
# Whose ID a box asks: the person's own at this employer unless its words or its place say otherwise (employer_id_box).
# Someone else's: an agency's or a recruiter's just before it (never "(including through an agency)" elsewhere in the
# label, which says nothing of whose the ID is); a person's ("Friend's employee ID": never "What's your WWID?", nor the
# applicant's, nor this employer's own, "Intel Corporation's WWID")
_NEAR_AGENCY = re.compile(rf"\b(?:recruiter|agency|agent|interviewer)s?(?: \w+){{0,2}} (?:{_ID_WORDS})")
_POSSESSIVE = re.compile(rf"(?i)((?:[\w&.-]+ ){{0,3}}[\w&.-]+)['’]s (?:\w+ )?(?:{_ID_WORDS})")
_CONTRACTIONS = frozenset({"what", "that", "it", "who", "there", "here", "where", "how", "he", "she", "let"})
_APPLICANT_WORDS = frozenset({"applicant", "candidate", "employee", "associate", "worker", "hire", "rehire", "intern",
                              "your", "own", "my"})
# Another employer's: in a block about a past job, a school or a reference...
_ANOTHER_BLOCK = re.compile(r"\b(?:work|employment|job) (?:experience|history)\b|\b(?:previous|prior|past|former|most "
                            r"recent|last) (?:employment|employers?|jobs?|positions?)\b|\b(?:experience|employment|"
                            r"employer|job|position)s? \d+\b|\beducation\b|\bschools?\b|\breferences?\b")
# ...or said so ("Previous Employer Employee ID", "Employee ID (previous company)"); never "a former company employee",
# one of this one's ("company employees"), nor "any other company in our group"
_ANOTHER_EMPLOYER = re.compile(r"\b(?:current|present|previous|prior|former|past|last|other|another|different|"
                               r"most recent|your) (?:employers?\b|(?:company|companies)\b(?! employees?\b)"
                               r"(?! (?:in|of|within) our\b))")
# ...or an organization named that isn't this one (_names_another): one worked for that the person's profile or the
# lists name; "a" one ("If you have worked for a government contractor"); or a name with an organization's word ("City
# of Phoenix", "Arizona Department of Corrections", "Banner Bank")
_WORKED_FOR = re.compile(r"(?i)\b(?:(?:employed|worked|work|working|hired|intern\w*|contract\w*) (?:by|for|at|with)|"
                         r"employees? of) ")
# (an employer worked for named so is this one: "worked for us", "worked at one of our sites", "Previously Employed With
# Us", "worked for this company")
_THIS_ONE_WORDS = frozenset("us our this here any one company organization organisation firm business employer".split())
_ORG_OF = re.compile(r"\b(?:City|County|State|Town|University|College|Department|District|Commonwealth) of (?:the )?"
                     r"[A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*)*")
_NAMED_ORG = re.compile(r"((?:[A-Z][\w&.'’-]* ){1,4})(Inc|Incorporated|Corp|Corporation|LLC|Ltd|Limited|Company|Co|"
                        r"Group|Holdings|PLC|University|College|Bank|Hospital|District|Department|Agency)\b")
# (words in capitals before an organization's word that name none: "Former Company Employee", "Your Previous Company")
_NO_NAME = frozenset("former current previous prior past our your the this any other parent same a an if for at with "
                     "of from in by id number employee employees badge wwid worker staff team member personnel "
                     "associate no".split())


def _id_label(label: Any) -> str:
    """A label as the ID rules read it: its notes and markers gone, "#" read as "number" ("Employee #")."""
    return re.sub(r"\s*#", " number", clean_label(_without_notes(str(label or ""))))


def _id_question(label: Any) -> str:
    """The words of a label that ask (_id_label's): the whole of one as long as a box's question (ID_LABEL_MAX); of a
    longer one, its clause that asks for an ID ("..., please provide your WWID so that we can locate your records"),
    else its last sentence, where that's as short as a question. "" for a notice that asks for none."""
    text = _id_label(label)
    if len(norm(text)) <= ID_LABEL_MAX:
        return text
    asks = [c for c in re.split(r"(?<=[.?!])\s+|[,;:]\s*", text) if _ASKS_FOR.search(c) and _ID_IN_WORDS.search(c)]
    if asks:
        return asks[-1]
    last = ([s for s in re.split(r"(?<=[.?!])\s+", text) if s.strip()] or [""])[-1]
    return last if len(norm(last)) <= ID_LABEL_MAX else ""


def _asks_an_id(label: Any) -> bool:
    """Does a label ask for an ID of the kind a person has at an employer (_EMPLOYER_ID), never a tax ID: its words, or
    a long one's that ask (_id_question)? Whose ID it is, employer_id_box says."""
    return bool(_EMPLOYER_ID.search(norm(_id_question(label)))) and not _TAX_ID.search(norm(_id_label(label)))


def _this_employers_names(job: dict) -> set[str]:
    """What the employer applied to may be called, as norm() writes it: its name, whole and without its legal words, its
    first word and its list entry's short names (_employer_names), its initials (_short_forms: "TI", "ASU", "AMD") and a
    short name its own name gives in brackets ("Ultra Clean Holdings (UCT)")."""
    company = str(job.get("company") or "")
    bare = re.sub(r"\([^)]*\)", " ", company)
    names = {norm(company), norm(bare), _employer_key(company), _employer_key(bare), *_employer_names(job),
             *(_short_forms(bare) if len(norm(bare).split()) >= 2 else set()),
             *(norm(b) for b in re.findall(r"\(([^)]*)\)", company))}
    return {n for n in names if n}


def _names_this_one(name: str, job: dict) -> bool:
    """Is `name` (words in a label) the employer applied to's: one of its names (_this_employers_names), or the same
    employer's name whole (_same_employer: "Intel Corporation" is Intel's)? "Intel Federal" is another's."""
    key = _employer_key(re.sub(r"['’]s$", "", name))
    return bool(key) and (key in _this_employers_names(job) or _same_employer(key, str(job.get("company") or "")))


# The names a label may give employers (_names_another), by the employer applied to and the person's employers: a
# pattern of them all, longest first, and whose each is. Kept while the lists stay as they were
_NAMED: dict[tuple, tuple[re.Pattern[str], dict[str, int]]] = {}
_THIS, _OTHER, _THIS_LEAD = 0, 1, 2  # (whose a name is: this employer's, another's, this one's first word)


def _employer_names_in_labels(job: dict, prof: Profile | None) -> tuple[re.Pattern[str], dict[str, int]]:
    """The names of employers a label may give, as norm() writes them, each with whose it is: this employer's own
    (_this_employers_names, but its first word alone); another's, never this one: the person's other employers in the
    profile (compared whole: _same_employer, so "City of Phoenix" isn't "City of Mesa") and the lists' employers that
    can't be this one (_may_be_employer: not "Intel" for Intel Federal), with their short names; and this one's first
    word, where it's no other's whole name ("Intel" on Intel Federal's form, for someone who worked at Intel, is
    Intel's)."""
    company = str(job.get("company") or "")
    mine: list[str] = []
    if prof is not None:
        mine = [str(c) for c in _listed(prof.get("history.previous_employers"))]
        mine += [str(e.get("company") or "") for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
        mine += [str(prof.get("experience.current_company") or "")]
    try:
        table, written = _alias_table()
    except Exception:  # (a companies file written oddly: the profile's employers alone)
        table, written = {}, {}
    key = (norm(company), tuple(sorted({norm(c) for c in mine if norm(c)})), id(table))
    if key in _NAMED:
        return _NAMED[key]
    whose: dict[str, int] = {}
    lead = _employer_names(job)[:1]
    own = _this_employers_names(job) - set(lead)

    def put(names: Any, kind: int) -> None:
        for n in names:
            if n and len(n.replace(" ", "")) >= 3 and (whose.get(n, _THIS_LEAD) == _THIS_LEAD or kind == _THIS):
                whose[n] = kind
    put(lead, _THIS_LEAD)
    for name in mine:
        if norm(name) and not _same_employer(name, company):
            bare = re.sub(r"\([^)]*\)", " ", name)
            put({norm(name), norm(bare), _employer_key(name), _employer_key(bare)}, _OTHER)
    for listed, aliases in table.items():
        name = written.get(listed, listed)
        if not _may_be_employer(name, company) and not _same_employer(name, company):
            bare = re.sub(r"\([^)]*\)", " ", name)
            put({listed, norm(bare), _employer_key(bare), *aliases,
                 *(norm(b) for b in re.findall(r"\(([^)]*)\)", name))}, _OTHER)
    put(own, _THIS)
    names = sorted(whose, key=len, reverse=True)
    pattern = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(n) for n in names) + r")(?![a-z0-9])") if names \
        else re.compile(r"(?!x)x")
    if len(_NAMED) > 64:
        _NAMED.clear()
    _NAMED[key] = (pattern, whose)
    return pattern, whose


def _names_another(text: str, label: str, job: dict, prof: Profile | None) -> bool:
    """Does a label (`text` as _id_label gives it, `label` as norm() writes it) name an organization that isn't the
    employer applied to: an employer the profile or the lists name, at its longest ("Example Fab Services" where this
    is Example Fab); the employer worked for, named ("If you have worked for Example Fab, ..." on another's form) or "a"
    anything but this one ("a government contractor"); or a name in capitals with an organization's word ("City of
    Phoenix", "Arizona Department of Corrections", "Banner Bank")? Words in capitals alone name no one: "Global Employee
    ID", "Security Badge Number", "Microchip Employee ID"."""
    pattern, whose = _employer_names_in_labels(job, prof)
    if any(whose.get(m[0]) == _OTHER for m in pattern.finditer(label)):
        return True
    named = [m[0] for m in _ORG_OF.finditer(text)]
    for m in _WORKED_FOR.finditer(text):
        # (the employer worked for: "a" one, or a name, never this one's: "us", "our sites", "the company"; the name
        # ends at a plain word, as a label in capitals writes it on: "Worked For Intel Corporation In Any Capacity",
        # "Employed By Intel Or Its Subsidiaries", the fourth review's)
        words = re.split(r"[^\w\s&'’.-]", text[m.end():], maxsplit=1)[0].split() + [""]
        if words[0].lower() == "the":
            words = words[1:]
        name: list[str] = []
        for word in words[1:] if words[0].lower() in ("a", "an") else words:
            if not word[:1].isupper() or norm(word) in _THIS_ONE_WORDS or name and norm(word) in _PLAIN_ID_WORDS:
                break
            name.append(re.sub(r"['’]s$", "", word))
        if words[0].lower() in ("a", "an"):
            named.append(" ".join(name) or "an organization")  # ("a government contractor": any but this one)
        elif name:
            named.append(" ".join(name))
    for m in _NAMED_ORG.finditer(text):
        words = m[1].split()
        words = words[max((i + 1 for i, w in enumerate(words) if norm(w) in _NO_NAME), default=0):]
        if words:
            named.append(f"{' '.join(words)} {m[2]}")
    return any(not _names_this_one(n, job) for n in named)


def _someone_elses(text: str, label: str, job: dict) -> bool:
    """Is the ID a box asks someone else's: a referrer's, a manager's, a reference's (_SOMEONE_ELSE), an agency's or a
    recruiter's (_NEAR_AGENCY), a person's ("Friend's employee ID", "Sponsor's"; never "What's your WWID?", the
    applicant's or this employer's own), or "their" where the label speaks to the person as "you" ("If an employee told
    you about this job, enter their employee number"; never "Former employees should enter their employee ID")?"""
    if _SOMEONE_ELSE.search(label) or _NEAR_AGENCY.search(label):
        return True
    if re.search(r"\b(?:their|his|her)\b", label) and re.search(r"\b(?:you|your)\b", label):
        return True
    for m in _POSSESSIVE.finditer(text):
        words = m[1].split()
        if norm(words[-1]) in _CONTRACTIONS or norm(words[-1]) in _APPLICANT_WORDS:
            continue
        if not any(_names_this_one(" ".join(words[i:]), job) for i in range(len(words))):
            return True
    return False


def employer_id_box(field: dict, job: dict | None, prof: Profile | None = None) -> bool | None:
    """Is this text box for the person's own ID at an employer (_asks_an_id), and is that employer the one applied to?
    The person's own here (True) unless its place or its words say otherwise: another employer's (False) where it's in
    a block about a past job, a school or a reference (_ANOTHER_BLOCK), where it says another employer ("Previous
    Employer Employee ID", "Employee ID (previous company)": _ANOTHER_EMPLOYER), or where it names an organization that
    isn't this one (_names_another: one of the person's other employers, `prof`'s, or the lists'). None where it's no
    such box: no ID asked, a tax ID, someone else's (_someone_elses), or not a text box (a list, a tick box)."""
    if field.get("kind", "text") not in ("text", "textarea") or not _asks_an_id(field.get("label")):
        return None
    text = _id_label(field.get("label"))
    label = norm(text)
    job = job or {}
    if _someone_elses(text, label, job):
        return None
    if _ANOTHER_BLOCK.search(norm(field.get("section"))) or _ANOTHER_EMPLOYER.search(label):
        return False
    return not _names_another(text, label, job, prof)


# The words that name no organization around an ID's in a label (id_names_this_employer), in any case: instructions,
# the words of a sentence, and an employee's kind or time with the employer ("Former", "Retiree", "Previously
# Employed", "Security", "If So", "(Leave Blank If Not Applicable)", "(Check Your Paystub)")
_PLAIN_ID_WORDS = frozenset(
    "please kindly enter provide type give list write fill include including share tell add select choose input "
    "confirm verify specify check leave blank use what whats is are was were be been being have has had do does did "
    "will would should must can could may might shall your you yours my our ours us we the a an n if so applicable "
    "optional required mandatory any all only for of at with from in on by to into through and or nor not no yes never "
    "as this that these those here there who whom which when where how it its their them they one ones than then also "
    "else otherwise e g eg ex example ie etc current currently former formerly previous previously prior past present "
    "existing old new internal external rehire rehires rehired re hire hires hired returning return retiree retirees "
    "retired alumni alumnus applicant applicants candidate candidates employee employees employed employment worked "
    "working personal security site building clearance badge badges number numbers num id ids identification wwid "
    "digit digits two three four five six seven eight nine ten date separation before again below above field box "
    "question answer note know known paystub pay stub other capacity subsidiary subsidiaries affiliate affiliates "
    "locate records record sites s".split())
# ...and, in small letters only, the words an organization's name may hold too ("global personnel", "staff", "work",
# "contract", "corporate"): in capitals together they may be a staffing firm's name ("Global Personnel", "Staff One",
# "The Work Number": the fourth review's)
_PLAIN_LOWER_WORDS = _PLAIN_ID_WORDS | frozenset(
    "global worldwide world wide corporate company companies employer organization organisation staff associate "
    "associates personnel team member members worker workers work contract contractor contractors contingent "
    "temporary temp seasonal permanent full part time intern interns internship unique official assigned last most "
    "recent active inactive legacy primary original valid group payroll agency".split())
# ...and an organization's or a government's word just before the ID, in any case ("federal employee ID"); never the
# verb "state" ("Please state your employee ID")
_ORG_BEFORE_ID = re.compile(rf"\b(federal|state|county|city|government|agency|university|school|district|doe|dod|"
                            rf"military)(?: \w+){{0,2}} (?:{_ID_WORDS})")
_STATE_THE_VERB = re.compile(r"(?i)\b(please|kindly|you|we|must|should)\s+state\b")
# the job systems' names, which a note in brackets may give ("Employee ID (Workday)"); never one that's a big
# employer's or a job board's name as well ("(Oracle)", "(SAP)", "(Indeed)" may be where the ID is from)
_SYSTEM_WORDS = frozenset(w for name in ATS_NAMES.values() for w in norm(name).split()) - {
    "oracle", "sap", "linkedin", "indeed"}


def _own_name_pattern(job: dict) -> re.Pattern[str] | None:
    """This employer's own names, as a label may write them (in any case, with a legal word and a possessive after
    them: "Intel Corporation's"): its name whole, with and without its legal words, its list entry's short names, its
    initials and a short name in brackets (_this_employers_names), and its first word where that's its own alone
    (_distinctive_first_word); never every word of its name ("Texas", "Arizona", "General")."""
    company = str(job.get("company") or "")
    if not norm(company):
        return None
    lead = _employer_names(job)[:1]
    names = (_this_employers_names(job) - set(lead)) | set(_distinctive_first_word(job))
    names = {n for n in names if n}
    if not names:
        return None
    alternatives = "|".join(r"\W+".join(re.escape(w) for w in n.split()) for n in sorted(names, key=len, reverse=True))
    legal = "|".join(sorted(_LEGAL_ENDINGS, key=len, reverse=True))
    return re.compile(rf"(?i)(?<![A-Za-z0-9])(?:the\s+)?(?:{alternatives})(?:[\s,]+(?:{legal})\b\.?)*(?:['’]s)?"
                      r"(?![A-Za-z0-9])")


def _distinctive_first_word(job: dict) -> list[str]:
    """This employer's first word, where it names this one alone: no plain or everyday word (_PLAIN_LOWER_WORDS,
    _EVERYDAY_NAMES), no place's or common first word (_COMMON_FIRST: "Texas", "Arizona", "General"), and no other
    employer's first word on the lists ("Grand" of Grand Canyon Education and Grand Canyon University). "Intel", "Lam"
    (Lam Research)."""
    lead = _employer_names(job)[:1]
    if not lead or " " in lead[0] or len(lead[0]) < 3 \
            or lead[0] in _PLAIN_LOWER_WORDS | _EVERYDAY_NAMES | _COMMON_FIRST:
        return []
    try:
        _, written = _alias_table()
    except Exception:  # (a companies file written oddly: the lists can't say it's another's too)
        written = {}
    company = str(job.get("company") or "")
    others = [name for name in written.values() if not _same_employer(name, company)]
    # (their first words alone: each one's short names would read the lists' files and the profile again, 170 times)
    if any(_lead_name(name) == lead[0] for name in others):
        return []
    return lead


def id_names_this_employer(field: dict, job: dict | None) -> bool:
    """Does an ID box's label name this employer's own ID positively, so the desk may fill it by itself (from the
    profile's employee_ids, an ID kept for this employer, an "N/A" written for every one) and remember an answer to it
    for this employer? Once its ID's own words, this employer's own names (_own_name_pattern: "TI" at Texas
    Instruments, "Intel Corporation's" at Intel) and its notes in brackets of plain words or a job system's name
    ("(Leave Blank If Not Applicable)", "(Workday)") are set aside, its other words are all plain ones
    (_PLAIN_ID_WORDS; in small letters, _PLAIN_LOWER_WORDS too), and no organization's or government's word comes
    just before the ID ("federal employee ID"). Never where another name, in capitals or small letters, a short name
    that isn't this one's, or such a word may make it another organization's ID ("Microchip Employee ID", "your
    microchip employee id", "TI badge number" or "Employee ID at Intel Federal" on Intel's form, "Global Personnel
    Employee ID", "Texas Employee ID" at Texas Instruments, "DOE BADGE NUMBER"): the reviews of the ID's change, rounds
    3 and 4: asking is harmless, filling another organization's box is not. employer_id_box says whether it's asked at
    all."""
    job = job or {}
    text = _STATE_THE_VERB.sub(r"\1 tell", _id_label(field.get("label")))
    own = _own_name_pattern(job)
    if own is not None:
        text = own.sub(" ", text)
    if _ORG_BEFORE_ID.search(norm(text)):
        return False
    text = _ID_IN_WORDS.sub(" ", text)
    text = re.sub(r"\(([^()]*)\)", lambda m: " " if all(
        norm(w) in _PLAIN_ID_WORDS | _SYSTEM_WORDS for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", m[1])) else m[0],
        text)
    return all(word.lower() in (_PLAIN_ID_WORDS if word[0].isupper() else _PLAIN_LOWER_WORDS)
               for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", text))


_UNFINISHED = re.compile(r"^(none|n ?a|no|not applicable)$|\b(no degree|not (completed|finished)|incomplete|"
                         r"unfinished|did not (complete|finish|graduate)|in progress|some|coursework|attended|"
                         r"expected|anticipated|graduating|candidate|pending)\b")


def finished_degree(value: Any) -> bool:
    """A degree the entry says was earned: not empty, nor "Not completed", "None", "No degree"
    or "Some college (no degree)", which an unfinished school is written as."""
    n = norm(value)
    return bool(n) and not _UNFINISHED.search(n)


def _graduated(prof: Profile, job: dict) -> Any:
    """The year the person graduated: never the last year at a school they didn't finish
    (an education_history entry with no degree), which would say they graduated."""
    year = prof.get("education.graduation_year")
    if year:
        return year
    finished = [e for e in _listed(prof.get("education_history"))
                if isinstance(e, dict) and finished_degree(e.get("degree"))]
    return finished[0].get("end") if finished else None


NOT_ATTENDING = "Not currently attending school"


def school_under_way(entry: dict[str, Any], today: date | None = None) -> bool:
    """A school whose entry says it ends later than now, or is under way ("present", "expected"), or ends in a way
    this can't read: its degree isn't the person's yet. One with no end said is not counted under way here (as before:
    most entries say when they ended). An end this year with no month counts as under way until the year is out: the
    conservative side for an answer (a May graduate may have to say so)."""
    end = entry_dates(entry)[1]  # (end, end_date, to, or a "dates" span's: the review of 0.3.187)
    if end in (None, ""):
        return False
    if is_present(end) or _PARTIAL_STUDY.search(norm(str(end))):
        return True  # ("present", "May 2027 (expected)")
    month, year = parse_month_year(end)
    if not year:
        return True  # (an end it can't read isn't taken for one that has passed)
    today = today or date.today()
    return int(year) > today.year or int(year) == today.year and (not month or int(month) >= today.month)


def _highest_degree(prof: Profile, job: dict) -> Any:
    """education.highest_degree, else the most recent school's degree, when that school is done: a Bachelor's whose
    school ends in 2027, or is under way, isn't the person's highest education yet ("Highest level of education
    completed" got "Bachelor's": the review of Oct 15). Then theirs to say."""
    value = prof.get("education.highest_degree")
    if value is None:
        entries = [e for e in _listed(prof.get("education_history")) if isinstance(e, dict)]
        if entries and school_under_way(entries[0]):
            # the first one done instead (an MS under way, a BS had: the BS), never the one under way
            done = next((e for e in entries[1:] if not school_under_way(e) and e.get("degree")), None)
            return done.get("degree") if done else None
        value = entries[0].get("degree") if entries else None
    return value


def degree_major(rule: str, prof: Profile) -> str:
    """What the degree a rule answers with is in ("" for any other rule): the major of the numbered school, else of the
    school _highest_degree takes the degree from. A degree the profile gives as its highest takes education.major and
    the majors of its schools of that level."""
    entry = _ENTRY_RULE.fullmatch(rule)
    if entry and entry.group(1) == "education_history" and entry.group(3) == "degree":
        entries = profile_entries(prof, "education_history")
        n = int(entry.group(2))
        return str(entries[n - 1].get("major") or "") if 0 < n <= len(entries) else ""
    if rule != "degree":
        return ""
    entries = [e for e in _listed(prof.get("education_history")) if isinstance(e, dict)]
    value = prof.get("education.highest_degree")
    if value is None:
        school = next((e for e in entries if not school_under_way(e) and e.get("degree")), None)
        if school is None:
            school = entries[0] if entries else {}
        return str(school.get("major") or prof.get("education.major") or "")
    level = degree_key(str(value))
    majors = [str(prof.get("education.major") or "")] + [
        str(e.get("major") or "") for e in entries
        if degree_key(str(e.get("degree") or "")) == level and not school_under_way(e)]
    return " ".join(m for m in majors if m)


def _enrolled(prof: Profile, job: dict) -> Any:
    """Currently enrolled in a degree program? No where every school the profile lists has ended
    (_expected_graduation's "not attending"). Never Yes: classes under way aren't a degree program."""
    return "No" if _expected_graduation(prof, job) == NOT_ATTENDING else None


def _expected_graduation(prof: Profile, job: dict) -> Any:
    """When the person expects to graduate: the year of a school still under way, or, when
    every school the profile lists has ended, that they aren't attending (a list's "I am
    currently not attending school"). Never a past year, as if still to come."""
    entries = [e for e in _listed(prof.get("education_history")) if isinstance(e, dict)]
    if not entries:
        return None
    today = date.today()
    ongoing: list[str | None] = []
    for e in entries:
        end = e.get("end")
        month, year = parse_month_year(end)
        if is_present(end) or end in (None, "") or not year:
            ongoing.append(None)  # under way, or not said when it ends
        elif int(year) > today.year or int(year) == today.year and month and int(month) >= today.month:
            ongoing.append(year)
        elif int(year) == today.year and not month:
            ongoing.append(None)  # this year, month not given: maybe still to come
    if ongoing:
        return next((y for y in ongoing if y), None)  # a school under way: its year, if the profile has one
    return NOT_ATTENDING


_AUTHORIZED = (r"authori[sz]ed to ((legally|lawfully) )?work|"
               r"^(do|does) you (currently )?(have|hold) (the )?(legal )?authori[sz]ation to work|"
               r"eligible to ((legally|lawfully) )?work|eligibility to work|eligible for employment|"
               r"legally (able|permitted|allowed) to work|right to work|"
               r"work authori[sz]ation|employment eligibility|unrestricted authori[sz]ation")


def _no_sponsorship(prof: Profile, job: dict, label: str = "") -> Any:
    """Yes means no sponsorship is needed ("…without sponsorship?", "…and do not require
    sponsorship?"). Asked together with being authorized, Yes needs both."""
    needs = prof.get("work_authorization.requires_sponsorship")
    if not isinstance(needs, bool):
        return None
    if re.search(r"authori[sz](ed|ation)|eligible|legally|able to work|for any employer", norm(label)):
        allowed = prof.get("work_authorization.authorized_to_work")
        if allowed is False or needs:
            return "No"
        return "Yes" if allowed is True else None
    return "No" if needs else "Yes"


# what the sponsorship would be for, not a second question: "...require visa sponsorship...
# to maintain your work authorization?" (Grant Thornton), "...require sponsorship in order to have work authorization in
# the United States?" (APS's SuccessFactors, run 56)
_FOR_AUTHORIZATION = re.compile(r"\b((in order )?to (obtain|maintain|keep|retain|continue|extend)|in order to (have|"
                                r"get|gain|secure|receive))( your| my| the)?( current)?( u s| us| united states)?"
                                r"( work| employment)? (authori[sz]ation|eligibility)\b|"
                                r"\bfor ((u s|us|united states) )?(work |employment )?authori[sz]ation\b")
# and the other half of a question that also asks whether they can work now ("Are you able to work in the US now, or
# will you need sponsorship to obtain work authorization?"): a single Yes or No can't answer both (the review of
# 0.3.146) (never what the sponsorship is for: "...require sponsorship to be able to work in the United States?"; nor a
# visa they have now: "Do you currently have a visa that will require sponsorship?")
_ABLE_NOW = re.compile(r"(?<!\bto be )\b(able|permitted|allowed|eligible) to (legally |lawfully )?work\b|\b(currently|"
                       r"already) (have|hold|possess)( it| (the right to work|work authori[sz]ation|"
                       r"authori[sz]ation))?( or| and|$)")


# The country of citizenship, asked as that and nothing more
_WHICH_COUNTRY = re.compile(
    r"(?:(?:please )?(?:list|select|indicate|choose|enter|provide) |what is )?(?:the |your )?(?:country of (?:your )?"
    r"citizenship|country (?:where|in which) you (?:hold|have) citizenship(?: (?:or )?permanent residen(?:ce|cy))?)")


def _citizenship(prof: Profile, job: dict, label: str = "") -> Any:
    """The profile's citizenship; where it names none but says the person is a U.S. citizen, the United States, to a
    question of the country of citizenship alone (never another or a second one)."""
    said = prof.get("work_authorization.citizenship")
    if said:
        return said
    return "United States" if prof.get("work_authorization.us_citizen") is True \
        and _WHICH_COUNTRY.fullmatch(norm(clean_label(label))) else None


# The one question of citizenship "Other" may answer, whole (Lam's): the applicant's own country of it now, and that a
# country not listed is Other. Any other word in it ("excluding", "for foreign nationals", "at birth") and it's asked
_ASKS_FOR_OTHER = re.compile(
    r"(?:for (?:the (?:sole )?purposes? of )?(?:determining )?export (?:control|licens(?:e|ing))(?: requirements?)?"
    r"(?: purposes?)?(?: only)? |export control )?"
    r"(?:please )?(?:provide|select|choose|indicate|list|enter|what is) your (?:(?:most recent|current|present) )?"
    r"country(?: region)? of citizenship(?: or (?:(?:legal|lawful) )?permanent residen(?:ce|cy))? "
    r"if (?:your country(?: region)?(?: of citizenship)?|it) is not (?:listed|in (?:the|this) list) (?:please )?"
    r"(?:choose|select) (?:the )?other")
# (and only under no heading, or one that names nothing but the form's part: never "Non-U.S. Citizens Only")
_PLAIN_SECTION = re.compile(r"(?:(?:application|job|export|control|compliance|licens(?:e|ing)|screening|questions?|"
                            r"questionnaire|information|requirements?|and|of|page|step|\d+)(?: |$))*")
_OF_THE_FAMILY = re.compile(r"\b(?:father|mother|parents?|guardians?|siblings?|brothers?|sisters?|spouse|husband|wife|"
                            r"partner|child\w*|famil\w*|relat\w*)\b")


def _export_choice(field: dict, prof: Profile, label: str) -> str | None:
    """The choice of two export-control lists whose words say what each means, from us_citizen or us_person alone
    (never a list's first choice, never a No): Microchip's "status as 'A' or 'B'", whose A names citizens, permanent
    residents and refugees; and a U.S. citizen's "Other" on a list of countries of citizenship that leaves the United
    States out and itself says to choose Other then (Lam's)."""
    if field.get("kind") not in ("select", "listbox", "combobox", "radio_group") \
            or not re.search(r"\bexport (?:control\w*|licens\w+|administration)\b", label):
        return None
    options = [str(o) for o in field.get("options") or [] if not is_empty_value(o)]
    citizen = prof.get("work_authorization.us_citizen") is True
    if re.search(r"\bstatus as a or b\b", label):
        a, b = ([o for o in options if norm(o).startswith(f"{x} ")] for x in "ab")
        if len(options) == 2 and len(a) == len(b) == 1 and norm(b[0]).startswith("b other ") \
                and re.match(r"a (?:u s|us) citizen\b", norm(a[0])) and "permanent resident" in norm(a[0]) \
                and not re.search(r"\b(?:not|non)\b", norm(a[0])) \
                and (citizen or prof.get("work_authorization.us_person") is True):
            return a[0]
        return None
    other = [o for o in options if norm(o) == "other"]
    if citizen and len(other) == 1 and same_country(prof.get("work_authorization.citizenship") or "United States",
                                                    "United States") \
            and _ASKS_FOR_OTHER.fullmatch(re.sub(r" (?:required|optional)$", "", label)) \
            and not clean_label(field.get("sublabel") or "") \
            and _PLAIN_SECTION.fullmatch(norm(field.get("section"))) \
            and not field.get("search") and not (field.get("paged") and len(field["options"]) >= PAGED_LIST_PAGE) \
            and not any(same_country(o, "United States")
                        or re.search(r"\b(?:united states|u s a?|usa|america|none|n a|not applicable|prefer|"
                                     r"decline|domestic|estados unidos|puerto rico)\b", norm(o))
                        for o in options):
        return other[0]
    return None


# A question's own definition of "sponsorship" ("By sponsorship we mean an employer filing for a work visa on your
# behalf..."), and the words in it that say what the visa is for: they ask nothing about being authorized now
_SPONSORSHIP_DEFINED = re.compile(r"\bsponsorship,? (?:we mean|means|refers to)\b", re.I)
_VISA_IS_FOR = re.compile(r"\b(?:to (?:obtain|extend|maintain)(?: or (?:obtain|extend|maintain))? your (?:work authori"
                          r"[sz]ation|authori[sz]ation to work|employment eligibility)|so that you are (?:legally )?"
                          r"authori[sz]ed to work)\b", re.I)


_NOT_ONLY_A_DEFINITION = re.compile(r"\b(?:spouses?|family|dependents?|select|answer|indicate)\b", re.I)


def _sponsorship(prof: Profile, job: dict, label: str = "") -> Any:
    """Will the person need sponsorship? Not answered when the same question also asks whether
    they're authorized ("Are you authorized … and will you require sponsorship?"), which a
    single Yes or No can't answer both halves of."""
    defined = _SPONSORSHIP_DEFINED.search(label)
    if defined and "?" not in label[defined.end():]:  # (a question after the definition is its own)
        after = label[defined.end():]
        rest_of_it = _VISA_IS_FOR.sub(" ", after)
        # (what is left out may be someone else's visa, or may say how to answer: then it's the person's to read)
        if rest_of_it != after and _NOT_ONLY_A_DEFINITION.search(after):
            return None
        label = label[:defined.end()] + rest_of_it
    rest = _FOR_AUTHORIZATION.sub(" ", norm(label))
    if re.search(_AUTHORIZED, rest) or _ABLE_NOW.search(rest):
        return None
    return _yn("work_authorization.requires_sponsorship")(prof, job)


def _age(invert: bool) -> Getter:
    """Over 18 (or, inverted, under). Not answered from age alone when the question also asks
    about working or sponsorship ("at least 18 and legally authorized to work…?")."""
    def g(prof: Profile, job: dict, label: str = "") -> Any:
        asked = norm(label)
        # "Are you over the age of 18 or will you be within the next 6 months?" (NV Energy's Oracle, run 176): over 18
        # now answers it Yes; anyone else's is theirs, who may turn 18 within those months. Only where that's all it
        # adds, a time to come that ends the question (never "... or will you be by your start date, and legally
        # authorized to work?": the review of 0.3.244)
        soon = re.search(r"\bor (will|would) (you )?(be|turn)\b", asked)
        if soon and not re.fullmatch(r"(?: 18(?: years(?: of age| old)?)?)?(?: (?:within|in) (?:the )?(?:next )?\w+ "
                                     r"(?:months?|weeks?|days?)| (?:by|before|prior to|on|at|upon|as of) "
                                     r"(?:the |your )?(?:start date|date of hire|time of hire|hire|hiring|time "
                                     r"(?:you start|of employment|employment begins)|first day(?: of work| of "
                                     r"employment)?|employment))?(?: required)?", asked[soon.end():]):
            return None
        # (nor from a count of 18 months, hours, credits or units, or 18 years of experience or
        # work: the review of Oct 15)
        if re.search(r"authori[sz]|sponsor|eligib|legally|permitted to work|able to work|right to work", asked) \
                or re.search(r"\b(months?|hours?|credits?|units?|experience|work(ed|ing)?)\b",
                             asked[:soon.start()] if soon else asked):
            return None
        # (nor a range, which being over 18 doesn't settle: "at least 18 but not yet 21", "between 18 and 20"; the
        # third review of the setup's age brackets, Dec 17)
        if re.search(r"\b(?:but|not yet|between|and (?:under|younger|less))\b", asked):
            return None
        said = _yn("work_authorization.over_18", invert=invert)(prof, job)
        # (nor a No where something else would do as well: "at least 18 years of age or have a high school diploma"
        # is the person's to answer when they aren't 18)
        other = re.search(r"\bor (?:have|hold|possess|are|an?|the)\b", asked) and not soon
        if other and (invert or said != "Yes"):
            return None
        return None if soon and (invert or said != "Yes") else said
    return g


_UNDER_18, _OVER_18 = _age(True), _age(False)


def _surely_over_18(answer: str) -> Getter:
    """An age under 18 asked about ("Are you 16 or older?"): `answer` for one the profile says is 18 or older. One who
    isn't may be 16 or 17, or not: theirs."""
    return lambda prof, job: answer if prof.get("work_authorization.over_18") is True else None


# "Are you at least 16 years of age?", "For Applicants in the U.S., are you sixteen (16) years old or older?" (Dutch
# Bros', Michaels', Texas Roadhouse's, Kroger's), and nothing more: never a range, a consent beside it, a work permit
# asked too, or 16 of anything else
_YOUNGER_AGE = r"(?:(?:14|15|16|17|fourteen|fifteen|sixteen|seventeen)(?: (?:14|15|16|17))?)"
# (Texas Roadhouse's note after it, which says no more: "(Applicants under age 16 are not eligible for hire)")
_TOO_YOUNG = (rf"(?: (?:applicants|candidates|employees|anyone) (?:under|younger than|below)(?: the)?(?: age(?: of)?)? "
              rf"{_YOUNGER_AGE}(?: years?(?: of age| old)?)? (?:are not eligible|is not eligible|cannot be hired|will "
              r"not be (?:hired|considered))(?: for (?:hire|employment))?)?$")
_AGE_OPENING = r"^(?:for applicants in the (?:u s|us|united states) )?are you (?:currently |now )?"
_OLDER_THAN_THAT = (rf"{_AGE_OPENING}(?:(?:at least|over(?: the age of)?) {_YOUNGER_AGE}(?: years?(?: of age| old)?)?"
                    rf"(?: (?:or|and) (?:older|over|above))?|{_YOUNGER_AGE}(?: years?(?: of age| old)?)?"
                    rf" (?:or|and) (?:older|over|above)){_TOO_YOUNG}")
_YOUNGER_THAN_THAT = (rf"{_AGE_OPENING}(?:under|younger than|less than|below)(?: the age of)? {_YOUNGER_AGE}"
                      r"(?: years?(?: of age| old)?)?$")


def _citizen_or_authorized(prof: Profile, job: dict) -> Any:
    """"Are you a U.S. citizen or authorized to work in the United States?" (Five Below's, live Dec 26): Yes for either,
    No only where the profile says the person isn't authorized (nor, then, a citizen)."""
    citizen, allowed = _us_citizen(prof, job), prof.get("work_authorization.authorized_to_work")
    if citizen == "Yes" and allowed is False:
        return None  # (the profile says two things)
    return "Yes" if citizen == "Yes" or allowed is True else "No" if allowed is False else None


_THE_US = r"(?:u s|us|usa|united states)(?: of america)?"
_CITIZEN_OR_AUTHORIZED = (
    rf"^are you (?:currently |either )?a (?:{_THE_US} citizen|citizen of the {_THE_US})(?: or national)?"
    r"(?: (?:or )?(?:an? )?(?:lawful |legal )?permanent resident)? or (?:are you )?(?:(?:an? )?(?:alien|person|"
    r"individual|noncitizen|non citizen) )?(?:(?:otherwise|legally|lawfully|currently) )*(?:(?:authori[sz]ed|eligible|"
    r"permitted) to (?:legally |lawfully )?work|(?:do you )?have (?:the )?(?:legal )?(?:authori[sz]ation|right) to "
    rf"work)(?: legally| lawfully)?(?: in the {_THE_US})?$")


# The date a form is signed on: "Date" alone is that on a signed form (Workday's disability
# self-identification, CC-305); "Signature Date" is not a signature
_SIGNED_DATE = re.compile(r"^date$|today s date|date signed|signature date|date of signature")


def date_form(field: dict) -> str:
    """How a box takes a whole date (strptime's form): a date input's ISO form; else in the order its hint shows (the
    form reader's `date`: "dd/mm/yyyy" is "%d/%m/%Y"); else the US month/day/year."""
    if field.get("input_type") == "date":
        return "%Y-%m-%d"
    hint = field.get("date")
    m = re.fullmatch(r"([dmy]+)([/.\-])([dmy]+)\2([dmy]+)", hint.lower()) if isinstance(hint, str) else None
    if not m or sorted(m.group(i)[0] for i in (1, 3, 4)) != ["d", "m", "y"]:
        return "%m/%d/%Y"
    return m.group(2).join({"d": "%d", "m": "%m"}.get(m.group(i)[0]) or ("%Y" if len(m.group(i)) > 2 else "%y")
                           for i in (1, 3, 4))


def _date_for(field: dict, day: date) -> str:
    """A day as the date box takes it: one part (Workday's Month / Day / Year boxes), or whole (date_form)."""
    sub = norm(field.get("sublabel"))
    if sub in ("month", "day", "year"):
        return {"month": f"{day.month:02d}", "day": f"{day.day:02d}", "year": str(day.year)}[sub]
    return day.strftime(date_form(field))


def _today_for(field: dict) -> str:
    """Today as the date box takes it."""
    return _date_for(field, date.today())


def _takes_date(field: dict) -> bool:
    """A box that takes a date, not words: a date input, a date picker (the form reader's `date`: Eightfold's
    "Select date"), or a date's part (Workday's Month / Day / Year)."""
    return bool(field.get("date")) or field.get("input_type") == "date" \
        or norm(field.get("sublabel")) in ("month", "day", "year")


# A date box asking the day the person can start ("Preferred Start Date", "Date available to start"): never another
# date's ("Start Date" alone is a past job's as often)
_START_DAY = re.compile(
    r"\b(preferred|available|availability|earliest|desired|possible|potential|anticipated|proposed|requested|target|"
    r"ideal)( possible| available)? (start|starting) date\b|\bavailable to (start|begin)\b|\bearliest (date|start)\b|"
    r"\bwhen (can|could|would|will) you (start|begin)\b|\bwhen (would|could|will) you be available\b|"
    r"\bsoonest\b.{0,30}\b(start|begin)\b|\bstart date availability\b")
# ... and not one asking when something else happens ("Earliest date available for an interview", "What is the earliest
# date you could interview?", "Anticipated start date of degree": the review's)
_OTHER_DAY = re.compile(r"\b(interview\w*|meet\w*|call|calls|assessment\w*|test\w*|orientation|degree\w*|graduat\w*|"
                        r"program\w*|course\w*|class\w*|shift\w*)\b")
# ... and the parts of a form whose bare "Date available" is such a day's, or a place's to live
_OTHER_DAYS_PART = re.compile(
    r"\binterview\w*|\b(?:phone|video|drug|medical|health|background) screen\w*|"
    r"\b(?:on ?site|site|office|campus) visits?\b|"
    r"\b(?:physical|medical) exam\w*|^(?:\w+ )?(?:housing|apartments?)$")
_BARE_START = re.compile(r"(?:earliest )?available start date|start date available|date available"
                         r"(?: for (?:work|employment))?")
# A wait that runs from something besides an offer ("2 weeks after graduation"): no day the profile says
_OTHER_START = re.compile(r"\b(graduat\w*|semester|term|school|class(es)?|course\w*|program|internship|contract|lease|"
                          r"move|moving|relocat\w*|visa|permit|clearance|background|screening|drug|summer|fall|spring|"
                          r"winter)\b")
# A start at once ("Immediately", "ASAP")
_AT_ONCE = re.compile(r"\b(immediate(ly)?|asap|as soon as possible|right away|now|today)\b")
# The forms a profile writes a date in
_DATE_FORMS =("%Y-%m-%d", "%m/%d/%Y", "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y")


def _start_on(value: Any) -> date | None:
    """The day the profile's earliest start (preferences.earliest_start, or the person's own answer) makes, for a
    box that takes a date: a date, as itself ("2026-11-01", "11/01/2026", "November 1, 2026"); "Immediately" today;
    a wait from an offer ("2 weeks after offer", "30 days notice", "1 month") today and the wait. None for anything
    else ("after graduation", "2-4 weeks", "December", a date gone by, "Immediately after 2 weeks notice"): never a
    day the profile doesn't say, nor a sooner one."""
    text = re.sub(r"\s+", " ", str(value or "")).strip().rstrip(".")
    for form in _DATE_FORMS:
        try:
            day = datetime.strptime(text, form).date()
        except ValueError:
            continue
        return day if day >= date.today() else None
    words = norm(text)
    if re.search(r"\d{4}", words) or _OTHER_START.search(words):
        return None  # (a date in another form, or a wait from something else)
    if _AT_ONCE.search(words) and (re.search(r"\d", words) or _WAIT.search(words)):
        return None  # (at once and after a wait both: "Immediately after 2 weeks notice", "ASAP, 2 weeks required")
    if re.fullmatch(r"(available )?(now|today|any ?time|as soon as possible)|(available )?immediately( available)?",
                    words):
        return date.today()
    days = _days(text)
    return date.today() + timedelta(days=days) if days is not None else None


def _gone_by(value: Any) -> bool:
    """Is it a date before today (an earliest start the profile has kept since)?"""
    text = re.sub(r"\s+", " ", str(value or "")).strip().rstrip(".")
    for form in _DATE_FORMS:
        with contextlib.suppress(ValueError):
            return datetime.strptime(text, form).date() < date.today()
    return False


def _dated(field: dict, ans: Answer | None) -> Answer | None:
    """An answer for a box that takes a date: to when the person can start, the day it makes (Eightfold's "Preferred
    Start Date" picker took none of "2 weeks after offer", and was skipped: issue #112, note 41), or none where it
    makes none; and no answer of the start rule's, nor the common question's words about a start, for another date's box
    (or one whose words don't say which). Any other answer as it is."""
    if ans is None or ans.value == SKIP or not _takes_date(field):
        return ans
    label = norm(clean_label(_without_notes(field.get("label") or field.get("name") or "")))
    start = bool(_START_DAY.search(label)) and not _OTHER_DAY.search(label) \
        and not _PAST_BLOCK.search(norm(field.get("section")))
    kept = next((e["match"] for e in config._bank_entries() if e["id"] == "start_date"), None)
    if ans.rule not in ("start_date", f"answers[{kept}]") and not start:
        return ans
    day = _start_on(ans.value) if start else None
    return Answer(_date_for(field, day), ans.rule) if day else None


def _relocate(prof: Profile, job: dict) -> Any:
    return _yn("preferences.willing_to_relocate")(prof, job)


def _veteran(prof: Profile, job: dict, label: str = "") -> Any:
    """The EEO veteran answer. "I am not a protected veteran" doesn't say whether the person is
    a veteran at all: "Are you a veteran?" is then theirs to answer, and a list's "I am not a veteran"
    isn't it. Unless the profile says they never served (background.military: false): then they're
    not a veteran, which every list's not-a-veteran or not-a-protected-veteran choice is (live test 2,
    issue #112, note 18: Workday's "I am not a veteran" list was left empty)."""
    v = prof.get("eeo.veteran")
    if not v:
        return None
    if (polarity(v) is False and re.search(r"\bprotected\b", norm(v)) and not is_decline(v)
            and prof.get("background.military") is False):
        return "I am not a veteran"
    asked = norm(label)
    if re.search(r"\bare you an? (u s |us |military )?veteran\b", asked) and "protected" not in asked \
            and polarity(v) is False and re.search(r"\bprotected\b", norm(v)):
        return None
    return v


_LEVELS = ["high_school", "associate", "bachelor", "master", "doctorate"]
# Education written the way setup writes it ("Bachelor's Degree", "Some college") or by a
# degree's full name: nothing an abbreviation could also be ("MA" is a Medical Assistant
# certificate too), nothing more ("Equivalent", "(expected 2027)")
_DEGREE_NAMES = [
    ("high_school", r"high school( diploma)?|ged|high school diploma or ged|ged or high school diploma"),
    ("associate", r"associate( s|s)?( degree)?|associate of (applied )?(science|arts)"),
    ("bachelor", r"bachelor( s|s)?( degree)?|bachelor of (science|arts|fine arts|business administration)"),
    ("master", r"master( s|s)?( degree)?|master of (science|arts|fine arts|business administration)"),
    ("doctorate", r"doctorate|ph d|doctor of philosophy"),
]


def _named_level(text: Any) -> int | None:
    """The rank in _LEVELS of a degree written as setup writes it, or by its full name."""
    n = norm(text)
    return next((_LEVELS.index(key) for key, pattern in _DEGREE_NAMES if re.fullmatch(pattern, n)), None)


# Partial study written the way setup writes it, and the most it lets the person have finished:
# only these, word for word ("Graduate coursework" or "Attended university" say other things)
_SOME_STUDY = [(-1, r"some high school"),
               (0, r"some college( no degree| coursework)?|college coursework( no degree)?")]


def _studied_level(text: Any) -> int | None:
    n = norm(text)
    return next((rank for rank, pattern in _SOME_STUDY if re.fullmatch(pattern, n)), None)


# A question asking for nothing but a level of education, maybe "or higher" (with degrees named
# after it: "(Master's degree, Ph.D., etc.)", Carvana's, Oct 2026, which _higher_examples reads):
# a field ("in Finance"), a kind of degree ("Bachelor of Science") or anything more ("from an
# accredited university") isn't one the profile can settle
_DEGREE_WORDS = "|".join(pattern[len(r"\b("):-len(r")\b")] for _, pattern in _DEGREES)
_DEGREE_NAME = rf"(?:an? )?(?:{_DEGREE_WORDS})(?: ?degrees?)?"  # ("master s?" takes a trailing space)
_DEGREE_ONLY = (r"^(?:do you (?:have|hold|possess) |have you (?:earned|completed|received) )?(?:an? |the )?"
                r"(?P<deg>high school diploma(?: or (?:a |an |its )?(?:ged|equivalent))?|ged|(?:associate|bachelor|"
                r"master)(?: s|s)? degree|doctorate(?: degree)?)(?P<higher> or (?:higher|above|greater)"
                rf"(?: (?:{_DEGREE_NAME}|e g|eg|i e|such as|including|etc|or|and))*)?(?: (?:required|preferred))*$")
_EXAMPLES_SPLIT = re.compile(r"[,/;()]|\b(?:or|and|e\.?\s?g|i\.?\s?e|such as|including|etc)\b\.?", re.I)


def _higher_examples(label: str, rank: int) -> bool:
    """The degrees a question names after "or higher" ("(Master's degree, Ph.D., etc.)") are
    examples of what's higher, so the question is the same without them, only when each is a
    degree above the level asked: "Master's or higher (MBA)" or "(Bachelor's)" asks something
    else, and so does one that isn't a degree at all ("(Bachelor's preferred)")."""
    m = re.search(r"\bor\s+(?:higher|above|greater)\b(.*)$", label, re.I | re.S)
    tail = m.group(1) if m else ""
    marker = re.search(r"\s*\b(?:required|preferred)\W*$", tail, re.I)
    if marker and tail[:marker.start()].count("(") == tail[:marker.start()].count(")"):
        tail = tail[:marker.start()]  # the question's own "required", not one inside the brackets
    for item in _EXAMPLES_SPLIT.split(tail):
        named = norm(item)
        if not named:
            continue
        key = degree_key(named)
        if not re.fullmatch(_DEGREE_NAME, named) or key is None or _LEVELS.index(key) <= rank:
            return False
    return True
# A field that says the degree isn't done ("Finance coursework", "Finance (expected 2027)", "ABD"), or
# isn't that degree ("Welding Certificate", "Juris Doctor", a diploma's equivalent: GED, HiSET, TASC, HSED)
_NOT_DONE_FIELD = re.compile(r"\b(expected|anticipated|pending|progress|ongoing|"
                             r"current\w*|pursuing|enrolled|incomplete|"
                             r"unfinished|not|some|coursework|withdr\w*|abd|candidate|graduating|toward\w*|partial\w*|"
                             r"hold|left|remaining|spring|summer|fall|winter)\b|'\d{2}\b")
# a diploma's equivalents, and degrees a field may show to be something other than the level written
_EQUIVALENT = r"ged|hiset|tasc|hsed|equivalen\w*|general educational development|general equivalency"
_NOT_THAT_DEGREE = re.compile(rf"\b(certificates?|juris|jd|md|pharm ?d|{_EQUIVALENT}|doctor of (medicine|pharmacy|"
                              r"dental|nursing|jurisprudence|osteopathic|veterinary|physical therapy|optometry|law))\b")


def _future_year(text: str) -> bool:
    """A year in a field still to come ("Finance 2027"): the degree isn't done."""
    return any(int(y) > date.today().year for y in re.findall(r"\b((?:19|20)\d{2})\b", text))


def _degrees_earned(prof: Profile) -> tuple[list[tuple[int, str]], bool]:
    """The degrees the person confirmed they finished (education.degrees_earned, which setup
    writes after asking about each), as (level rank, kind: "ged" for a GED, else ""), and
    whether anything there couldn't be read: a level not one of _LEVELS, "ged" or a degree as
    setup writes it; anything besides a level and a field (a status); a field saying the
    degree isn't done, or is something else (a certificate, a JD, a diploma's equivalent)."""
    raw = prof.get("education.degrees_earned")
    entries = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    out: list[tuple[int, str]] = []
    unread = raw is not None and not isinstance(raw, (list, dict))
    for d in entries:
        if not isinstance(d, dict) or set(d) - {"level", "field"}:
            unread = True
            continue
        written = str(d.get("field") or "").lower()
        field = norm(written)
        level = norm(d.get("level")).replace(" ", "_")
        if _NOT_DONE_FIELD.search(written) or _future_year(field) or level != "ged" and _NOT_THAT_DEGREE.search(field):
            unread = True
            continue
        if level == "ged":
            out.append((0, "ged"))
            continue
        rank = _LEVELS.index(level) if level in _LEVELS else _named_level(d.get("level"))
        if rank is None or level != "high_school" and "ged" in level:
            unread = True
            continue
        out.append((rank, ""))
    return out, unread


def _has_degree(prof: Profile, job: dict, label: str = "") -> Any:
    """"Do you have a Bachelor's degree?". Yes only from the degrees the person confirmed they
    finished (education.degrees_earned): one at that level (or above it, when the question says
    "or higher"); a GED answers for a GED, never for a diploma. No when the most the person has
    finished, by the highest education the profile states as setup writes it ("Some college",
    "Associate's Degree") and those degrees, is below the level asked, and no school it lists
    names a degree that isn't. Else the person's to say: free-text education can't tell a
    degree earned from one under way, and a field or condition is theirs to judge."""
    asked = clean_label(label)  # as the rule read it: without "(Required)" or "(Yes/No)"
    shape = re.match(_DEGREE_ONLY, norm(asked))
    level = degree_key(shape.group("deg")) if shape else None
    if not shape or level is None:
        return None
    rank = _LEVELS.index(level)
    if shape.group("higher") and not _higher_examples(asked, rank):
        return None
    earned, unread = _degrees_earned(prof)
    higher = bool(shape.group("higher"))
    # a high school diploma isn't a GED, nor a GED a diploma; "a high school diploma or GED" is either, and so is "a
    # high school diploma or equivalent" (Desert Financial's UKG Pro, run 56), but not "...or equivalent experience"
    deg = shape.group("deg")
    kinds = ({"", "ged"} if rank > 0 or "diploma" in deg and re.search(r"\b(ged|equivalent)$", deg)
             else {"ged"} if deg == "ged" else {""})
    if kinds == {""} and rank == 0 and re.fullmatch(rf"(a )?({_EQUIVALENT})( diploma| certificate)?",
                                                    norm(prof.get("education.highest_degree"))):
        return None  # a diploma asked of someone whose highest is a GED (or HiSET...): theirs to say
    if any((r == rank and kind in kinds) or r > rank and higher for r, kind in earned):
        return "Yes"
    if unread:
        return None  # a degree it couldn't read may be the one asked about
    history = prof.get("education_history")
    if history is not None and not isinstance(history, list):
        return None  # written some other way: not read
    highest = prof.get("education.highest_degree")
    stated = _named_level(highest)
    if stated is None:
        stated = _studied_level(highest)
    if stated is None:
        # no highest education stated, or one it can't read ("MBA"): the confirmed degrees are only the least
        return None
    if max([stated, *(r for r, _ in earned)]) >= rank:
        return None
    for e in history or []:  # every school's degree is none (written so: setup's "" for one not finished), or below
        if not isinstance(e, dict) or "degree" not in e:
            return None
        degree = str(e.get("degree") or "").strip()
        listed = _named_level(degree)
        if degree and (listed is None or listed >= rank):
            return None
    return "No"


def _us_person(prof: Profile, job: dict) -> Any:
    """A U.S. person (a citizen, permanent resident, refugee or asylee): the profile's answer,
    or Yes for a U.S. citizen, who is one."""
    v = prof.get("work_authorization.us_person")
    if isinstance(v, bool):
        return "Yes" if v else "No"
    return "Yes" if prof.get("work_authorization.us_citizen") is True else None


def _employed_now(prof: Profile, job: dict) -> Any:
    """Whether the person has a job now: a work history entry that hasn't ended. None when the
    profile lists no work at all."""
    entries = [e for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
    if not entries:
        return None
    return "Yes" if any(is_present(entry_dates(e)[1]) or e.get("current") is True for e in entries) else "No"


def _lives_in(prof: Profile, job: dict, label: str = "") -> Any:
    """"Do you currently live in Arizona?", "...in the Phoenix area?": from the profile's
    address. A state is the address's state; a city the address's city or, asked about its
    area, a town in its metro area (Arizona's). A distance is the person's to judge."""
    asked = norm(label)
    m = re.search(r"\b(?:live|living|reside|residing|located|based) in (?:the )?(.+)$", asked)
    if not m or re.search(r"\d|\bmiles?\b|\bwithin\b|commut|distance|relocat|\bor\b", asked):
        return None
    place = m.group(1).strip()
    area = bool(re.search(r"\b(area|metro\w*|region|valley)$", place))
    place = re.sub(r"\s*\b(metro(politan)? area|metro|area|region|valley)$", "", place).strip()
    state = str(prof.get("personal.address.state") or "").strip()
    home_code = state.upper() if state.upper() in US_STATES else next(
        (code for code, name in US_STATES.items() if norm(name) == norm(state)), None)
    if place in _US_NAMES:
        country = norm(prof.get("personal.address.country"))
        return ("Yes" if country in _US_NAMES else "No") if country else None
    asked_code = place.upper() if len(place) == 2 and place.upper() in US_STATES else next(
        (code for code, name in US_STATES.items() if norm(name) == place), None)
    if asked_code:
        return ("Yes" if asked_code == home_code else "No") if home_code else None
    city = norm(prof.get("personal.address.city"))
    if not city or not home_code:
        return None
    if place == city:
        return "Yes"
    if home_code == "AZ" and area and _az_metro(place) and _az_metro(city):
        return "Yes" if _az_metro(place) == _az_metro(city) else "No"
    return None


def _local_or_relocate(prof: Profile, job: dict, label: str = "") -> Any:
    """"Are you located within 100 miles of a campus, or willing to relocate?": Yes when the
    person would move, or lives in the metro area of a place the job names (Tempe for a
    Phoenix job). Else the person's to answer, as is "do you live nearby, or will you need to
    relocate?", which asks which, not whether."""
    asked = next((part for part in re.split(r"[.?!]\s+", label) if re.search(r"relocat", part, re.I)), "")
    if not (re.match(r"\s*(are|do|would|will|can)\s+you\b", asked, re.I)
            and re.search(r"\bor (are you |would you be )?(willing|able|open) to relocat", norm(asked))):
        return None  # not a yes-or-no question: "Which campus are you near, or are you willing to relocate?"
    if prof.get("preferences.willing_to_relocate") is True or lives_near(prof, str(job.get("location") or "")):
        return "Yes"
    return None


# A question of whether, or how much, the person would travel; and one that only has the word in it: an employer's name,
# a policy, a trip taken (Allegiant Travel Company's "Do you consent to Allegiant sharing your ... information",
# answered Yes, Dec 25 2026)
_WOULD_TRAVEL = re.compile(
    r"\b(willing\w*|able|ability|available|availability|open|comfortable|ok|okay|prepared|ready|can|could|will|would|"
    r"interested|prefer\w*|expect\w*|requir\w*|needs?|needed|necessary|percent\w*|how (much|often|far)|amount|up to|"
    r"travels|involv\w*|includ\w*)\b|^travel\w*( for work)?$")
_TRAVEL_BY_NAME = re.compile(
    r"\btravel (compan|cent(er|re)s?\b|agen|polic|deal|industr|insurance|nurs|leisure|expens|reimburs|offer|news|"
    r"document|histor|services?\b|group\b|inc\b|llc\b)|\btravell?ed\b|\btravel (and|&) (leisure|tourism|expense)")


def _travel(prof: Profile, job: dict, label: str = "") -> Any:
    """Willing to travel: not whether anything stops the person travelling, nor a passport, nor
    travel abroad, which a willingness to travel (some of the time) doesn't say."""
    if re.search(r"restrict|passport|prevent|limitation|visa|unable to|not able to|anything that|international|"
                 r"overseas|abroad|outside (of )?(the )?(u s|us|united states|country)|"
                 # (getting to work: "reliable transportation to travel to work?", the review of Oct 15; never a
                 # customer's site, which is the travel asked about: the review of 0.3.187)
                 # (a date to travel, or to be there for it, is no yes or no)
                 r"^(?:(?:what|which) )?(?:(?:is|are) )?(?:(?:the|your) )?(?:(?:earliest|first) )?dates?\b|"
                 r"\b(?:what|which) dates?\b|"
                 r"(reliable|own|dependable|personal) transportation|commut|to and from (work|home|the (job|"
                 r"work) ?site)|travel to work\b(?! at| on| in| with)|travel to the (job|work) ?site",
                 norm(label)) or _TRAVEL_BY_NAME.search(norm(label)):
        return None
    if label and "%" not in label and not _WOULD_TRAVEL.search(norm(label)):
        return None
    v = prof.get("preferences.willing_to_travel")
    percent = r"(\d+) ?(?:%|percent|per cent)"
    asked, mine = re.findall(percent, label, re.I), re.findall(percent, str(v or ""), re.I)
    if asked and max(map(int, asked)) > (max(map(int, mine)) if mine else 100):
        return None  # more travel than the profile agrees to: the user decides
    if isinstance(v, bool):
        return "Yes" if v else "No"
    return v


_CODE_WORDS = r"(the |your )?((country|location|international|area) )?(dial(ing)?|calling|country|location) code"
# a box's label that names no more than a number (iCIMS's "Number"): its autocomplete says whose
_BARE_NUMBER = re.compile(r"(number|no)?")


def _phone(prof: Profile, job: dict, label: str = "") -> Any:
    """The phone number; with its dial code where the box asks for it ("including country code",
    "must include your location code"), not where it says not to, and as bare digits where it
    says so ("no spaces or dashes": EMD Electronics' "+1##########", Oct 2026)."""
    phone = prof.get("personal.phone")
    if not phone:
        return phone
    asked = norm(label)
    code = "+" + re.sub(r"\D", "", str(prof.get("personal.phone_country_code", "+1")))  # (YAML reads +1 as 1)
    if code == "+":
        code = "+1"
    without = re.search(rf"\b(do not|don t|dont|without|no|exclude|excluding) (include |including |incl |add |the )?"
                        rf"{_CODE_WORDS}", asked)
    with_code = not without and re.search(rf"\b(including|incl|include|with|plus) {_CODE_WORDS}", asked)
    written = str(phone).strip()
    digits = re.sub(r"\D", "", written)
    # the number without its dial code, when it's written with it ("+1 480-555-0100", "1-480-555-0100")
    national = digits[len(code) - 1:] if (written.startswith("+") and digits.startswith(code[1:])
                                          or code == "+1" and len(digits) == 11 and digits.startswith("1")) else digits
    if re.search(r"\bno (spaces|dashes)|without (spaces|dashes)|digits only|numbers only", asked):
        return f"{code}{national}" if with_code else national
    if code == "+1" and len(national) == 10 and re.search(r"(?:^|[^\d+#\s-])\s*#{3}-#{3}-#{4}", label):
        # a US number written as the box shows it (Edward Jones' "###-###-####. NOTE: Phone number MUST include
        # dashes.", run 86), with its dial code where the box asks for it (never under a "1-###-..." or "+1 ###-..."
        # mask: the review's)
        dashed = f"{national[:3]}-{national[3:6]}-{national[6:]}"
        return f"{code} {dashed}" if with_code else dashed
    if with_code and not written.startswith("+"):
        bare = re.sub(r"^\s*1[\s.-]*", "", written) if national != digits else written
        return f"{code} {bare}"
    if without and national != digits:
        return national
    return phone


def _masked_phone(prof: Profile, job: dict, label: str = "") -> Any:
    """The phone number for a long box that asks for it and shows the format it's written in (Edward Jones'
    "###-###-####", run 86): only where the label shows that mask; else the box is the person's to answer."""
    return _phone(prof, job, label) if re.search(r"#{3}-#{3}-#{4}", label or "") else None


def phone_digits(shown: Any, prof: Profile, label: str = "") -> str | None:
    """The profile's phone, as the desk writes it for a box with this label (_phone) and the box shows it, with dashes,
    brackets, dots or spaces ("480-555-0199"), in its digits alone ("4805550199"; "+14805550199" where it shows a
    "+"): for a box the page calls invalid so written (EMD Electronics' Phenom, run 170, takes no dashes beside its
    own country code list). None for a box that shows anything else (another number, the profile's written another
    way, as a resume parse may: the profile's answer for the box goes there first), or one in digits already."""
    shown = str(shown or "").strip()
    phone = str(prof.get("personal.phone") or "").strip()
    if not phone or not re.search(r"\d[\s().-]+\d", shown) or re.search(r"[^\d\s().+-]", shown):
        return None
    if shown != str(_phone(prof, {}, label) or "").strip():
        return None
    code = re.sub(r"\D", "", str(prof.get("personal.phone_country_code", "+1"))) or "1"  # (YAML reads +1 as 1)
    digits, own = re.sub(r"\D", "", shown), re.sub(r"\D", "", phone)
    # the profile's number without its dial code, as _phone reads it
    national = own[len(code):] if (phone.startswith("+") and own.startswith(code)
                                   or code == "1" and len(own) == 11 and own.startswith("1")) else own
    if digits in (national, code + national):
        return ("+" if shown.startswith("+") else "") + digits
    return None


def phone_cut(shown: Any, prof: Profile) -> bool:
    """Does a box show the profile's US number, written with its 1, without its last digits ("(148) 055-50…")? Its
    mask or length took the code for the number's start: another number, so never left there."""
    own, digits = (re.sub(r"\D", "", str(v or "")) for v in (prof.get("personal.phone"), shown))
    return len(own) == 11 and own.startswith("1") and 7 <= len(digits) < 11 and own.startswith(digits)


def phone_other_way(shown: Any, prof: Profile, international: bool = False) -> str | None:
    """The number a box shows, where it is the profile's phone, written the other plain way for a box the page calls
    invalid: its digits alone, or, for an `international` box (one that takes its country code, with no list for it
    beside), "+", the code and the number. Where the profile or the box writes it with a "+", only ever "+" and its own
    digits. None for any other number, where a code can't be added for certain, and where the box shows it that way
    already: the number itself is never changed."""
    shown = str(shown or "").strip()
    if re.search(r"[^\d\s().+-]", shown):
        return None
    code = re.sub(r"\D", "", str(prof.get("personal.phone_country_code", "+1"))) or "1"
    phone = str(prof.get("personal.phone") or "").strip()
    digits, own = re.sub(r"\D", "", shown), re.sub(r"\D", "", phone)
    national = own[len(code):] if (phone.startswith("+") and own.startswith(code)
                                   or code == "1" and len(own) == 11 and own.startswith("1")) else own
    if len(national) < 7:
        return None
    other: str | None
    if phone_cut(shown, prof) or code == "1" and digits == national != own and not international:
        other = national  # (the box takes no code: one that showed the number without it, or cut it short for it)
    elif phone.startswith("+"):  # (its code is its own, whatever phone_country_code says or lacks)
        other = f"+{own}" if digits in (own, national) else None
    elif digits not in (national, code + national):
        other = None
    elif shown.startswith("+"):
        other = f"+{digits}"
    elif not international:
        other = digits
    else:  # (a code added to a number without one: a US number of ten digits; elsewhere never before a trunk 0)
        sure = len(national) == 10 if code == "1" else not national.startswith(("0", code))
        other = f"+{code}{national}" if sure else None
    return None if other == shown else other


# The kinds of phone a form's boxes name (the alias groups of a phone's type, in _COUNTRY_ALIASES)
_PHONE_KINDS = {"mobile": r"mobile|cell(?:ular)?", "home": r"home|landline", "work": r"work|business|office"}
_ANY_PHONE_KIND = "|".join(_PHONE_KINDS.values())
# A box that names its kind: Taleo's "Work Phone Number", "Cellular Number ..." (Kforce's goes on with a
# notice about its text messages), "Phone (Home)", "Mobile"; not "Phone Number", which names none
_PHONE_BOX_KIND = re.compile(rf"^(?:(?P<lead>{_ANY_PHONE_KIND})(?: (?:tele)?phone| number| no)\b|"
                             rf"(?:tele)?phone(?: number| no)? (?P<trail>{_ANY_PHONE_KIND})$|(?P<bare>mobile|"
                             r"cell(?:ular)?)$)")
# A label that goes on after its box's name for as long as the employer likes, so no matter how long: only
# a box named by kind (not "Mobile apps you have built"), and never one that asks for consent or signs the
# person up for marketing, alerts or a newsletter (a notice that its texts are "non-marketing" is no sign-up)
_PHONE_SIGN_UP = (r"(?<!non )\bmarketing|\bjob alerts?|\bnewsletters?|\bpromotion\w*|\bsubscri\w*|\bopt(?:ing)? in|"
                  r"\bconsent|\bagree|\bsend me|\bsimilar jobs|\btalent (?:community|network)")
_LONG_PHONE_BOX = rf"^(?!.*(?:{_PHONE_SIGN_UP}))(?:{_ANY_PHONE_KIND})(?: (?:tele)?phone| number)\b"
# What a long label that asks to "enter the phone number" may say that makes it not the person's own number to give:
# someone else's, an explanation, texts or automated calls (the review of 0.3.167)
_NOT_OWN_PHONE = (r"\b(?:next of kin|spouse|partner|family|relatives?|parents?|guardian|"
                  r"referee|referen\w*|supervisor\w*|"
                  r"manager\w*|recruiter|agency|emergency|explain|why|reason|tell us|not able|unable|cannot|prefer not|"
                  r"another way|sms|text\w*|updates|whatsapp|autodial\w*|automated|pre ?recorded|"
                  # (a sign-up under other words, another's number under other words: the second review's)
                  r"notif\w*|alerts?|inform\w*|future|"
                  r"other (?:positions|roles|opportunities)|new (?:roles|openings|jobs)|"
                  r"similar roles|stay (?:connected|in touch)|hear about|boss|colleague\w*|co ?workers?|"
                  r"employ(?:er|ment)\w*|current job|previous|former|prior)\b")


def _phone_kind_of(word: str) -> str | None:
    return next((kind for kind, words in _PHONE_KINDS.items() if re.fullmatch(words, word)), None)


def _phone_box_kind(label: str) -> str | None:
    """The kind of phone a box names ("mobile", "home" or "work"), or None for a plain one."""
    m = _PHONE_BOX_KIND.match(label)
    return _phone_kind_of(m.group("lead") or m.group("trail") or m.group("bare")) if m else None


def _other_kind_of_phone(label: str, prof: Profile) -> bool:
    """A box for a kind of phone other than the profile's ("Work Phone Number" for a mobile): the
    profile's one number isn't of that kind, so it's the person's. The profile's phone_type is
    "Mobile" unless it says otherwise; one that is none of the three fits no box named by kind."""
    if re.search(r"^(alternat\w*|secondary|second|other|additional|backup|another)\b|\b(alternat\w*|secondary|other|"
                 r"additional|backup|another) ((tele)?phone|number|contact)", norm(label)):
        return True  # (the profile's one number isn't its alternate: the review of Oct 15)
    box = _phone_box_kind(label)
    return (box is not None
            and box != _phone_kind_of(re.sub(r" (?:tele)?phone$", "", norm(prof.get("personal.phone_type", "Mobile")))))


# A box for another person's details: a reference's, a supervisor's, an emergency contact's, a relative's
# ("Family Name" is the person's own last name)
_SOMEONE_ELSE = re.compile(r"\b(referen\w*|referee\w*|emergency|next of kin|supervisor\w*|manager\w*|referr\w*|"
                           r"contact (?:person|name)|relationship|relatives?|"
                           r"family(?! (?:or )?(?:last name|surname|name)s?\b)|spouse)\b")
# A recruiter's, an agency's or an interviewer's details: by the label's own words, never its note ("Email (our
# recruiter will contact you)" is the person's), or a section naming that party's ("Agency
# Information": the review of 0.3.187)
_ROLE_PARTY = re.compile(r"\b(recruiter|agency|agent|interviewer)s?\b")
_ROLE_SECTION = re.compile(r"\b(recruiter|agency|agent|interviewer)s? (information|details|contact)")
# A box for another party's details, by its own words ("Employer Phone", "School Zip Code") or
# its section's ("Most Recent Employer", "High School")
_OTHER_PARTY_LABEL = re.compile(r"\b(employer\w*|company|business|school)\b")
_OTHER_PARTY_SECTION = re.compile(r"\b(employer\w*|school)\b")
_EEO_RULES = {"gender", "hispanic", "race", "veteran", "disability", "sexual_orientation"}
# A question about someone in the person's family ("Gender of your spouse", "Are you the spouse of a veteran?"),
# not a family word in passing ("we partner with veterans", "family and medical leave")
_FAMILY = re.compile(r"\b(your|their) (spouse|husband|wife|partner|parents?|child(ren)?|dependents?|relatives?|family"
                     r"( members?)?|household( members?)?|next of kin)\b|\bhousehold members?\b|\b(spouse|husband|wife|"
                     r"widow\w*|partner|parent|child|dependent|relative|family member) of (a|an|the|any)\b")
_CONTACT_RULES = {"email", "first_name", "middle_name", "last_name", "preferred_last_name", "preferred_name",
                  "preferred_full_name", "full_name",
                  "phone_type",
                  "phone_code", "phone_ext", "phone", "address1", "address2", "city", "postal_ext", "postal",
                  "county", "state", "home_state", "country", "website", "linkedin"}

# The box for an apartment or a unit: an address's second line, or one that names a unit and nothing else ("Apt, suite,
# etc. (optional)"), never a street's box that takes both ("Street Address, Apt/Suite"), a program ("Office Suite") or a
# country ("United States")
_UNIT_WORDS = (r"(?:apartment|apt|suite|ste|unit|number|no|num|floor|building|bldg|room|lot|space|etc|or|and|if|any|"
               r"applicable|optional|other|address|line|home|mailing|current|your|please|enter|the)")
_UNIT_BOX = (rf"\baddress (?:line )?2\b|^street (?:address )?(?:line )?2\b|"
             rf"^(?:street )?address (?:line two|cont|continued)$|"
             rf"^(?:{_UNIT_WORDS} )*(?:apartment|apt|suite|ste|unit)(?: {_UNIT_WORDS})*$")
# An address that isn't where the person lives now, by a box's label: never given their unit
_NOT_HOME = (r"\b(?:previous|former|prior|past|landlord|employers?|school|emergency|references?|supervisor|military|"
             r"work (?:experience|history)|employment history)\b")
# ... and by its section, which may say anything of the form ("Previous Applicants", "Military and Personal
# Information"): only words about another home or another party
_OTHER_HOME = (r"\b(?:previous|former|prior|past|last|old) (?:\w+ )?(?:address\w*|residences?|homes?)\b|"
               r"\blandlords?\b|\b(?:employers?|owners?|business|company|school)(?: s)? (?:\w+ )?address\w*|"
               r"\bemergency contacts?\b|\bmilitary service\b")
# The boxes of an address besides its street and unit, which may stand between the two
_ADDRESS_PART = r"\b(?:city|town|suburb|state|province|county|country|zip|postal|postcode)\b"

_DEVICE_TYPE = r"^device type$"


def _phones_to_choose_from(field: dict) -> bool:
    """Is every choice of this box (its placeholder aside) a kind of phone: Mobile, Cell Phone, Landline, Home, Work?"""
    choices = [norm(str(o)) for o in field.get("options") or [] if not is_empty_value(str(o))]
    return bool(choices) and all(_phone_kind_of(re.sub(r" (?:tele)?phone$", "", c)) for c in choices)


# Getters that read the question itself, not only the profile
# A background question's answer is a choice: a text box with its words is a follow-up ("If yes,
# list the names of relatives employed here", "Branch of military service"), never "No"
_YES_NO_KINDS = {"select", "listbox", "combobox", "radio_group"}


def _reads_question(getter: Getter) -> bool:
    return getter in _READS_QUESTION or bool(getattr(getter, "reads_question", False))


_READS_QUESTION = {
    _citizenship, _contracted_here, _no_relatives_named, _relatives, _government, _travel, _previously_employed,
    _currently_employed, _no_sponsorship, _sponsorship, _UNDER_18, _OVER_18, _phone, _masked_phone,
    _local_or_relocate, _lives_in, _veteran, _has_degree, _citizenship_proof, _clearance_held, _clearance_said,
    _us_service, _military, _work_proof, _dod_employee}

HOW_HEARD = (r"(how|where) did you (first )?(hear|find|learn (about|of|that))|"
             r"\bhow you (first )?(heard|found out|learned|learnt) (about|of) (us|(this|the|our) (job|position|"
             r"opening|role|opportunity|posting|vacancy|company|organization)s?)\b|"
             r"source of (application|referral)|^source$")
# ("Where did you learn to weld?" is no source: the review of Oct 15)
# A list's how-heard question in words that need its choices to say so: those words about something they don't name
# ("Please indicate how you heard"; "Explain how you learned of our safety culture" asks something else), or the source
# by its name (Clark County School District's Taleo "Source Type . Required" under "Source Tracking Please indicate how
# you heard about this job.", live run 158). Never a text box's ("Referral Source", "Candidate Source": a referrer's or
# a recruiter's words), nor another source ("Source of income", "Source type of income"): the review of
# fix-notice-source
HOW_HEARD_LIST = (r"\bhow you (first )?(heard|found out|learned|learnt) (about|of)\b|"
                  r"^source (type|tracking)$|^(recruitment|referral|applicant|candidate|hiring) source$")
_SOURCE_LISTS = {"select", "listbox", "radio_group", "combobox"}
# The words that say the hours a week are the person's wish (hours_per_week): "are you looking", "would you like"
_WANTS_TO = (r"(?:are you (?:looking|available|hoping|wanting|seeking)|would you (?:like|prefer)|"
             r"do you (?:want|wish|prefer|hope))")
# An hourly figure's words, and a pay's (hourly_pay)
_HOURLY = r"(?:hourly|per hour|an hour|per hr|an hr)"
# The slash of a "Salary/Hourly expectations", read as the "or" it stands for before norm() drops it
_EITHER_UNIT = re.compile(r"(?<=\bsalary)\s*/\s*(?=hourly\b)", re.I)
_PAY = r"(?:pay rate|rate of pay|pay|wage|rate)"
# The plain question about the hourly pay wanted, from its first word to its last (hourly_pay, _takes_kept_pay)
_HOURLY_ASKED = (rf"^(?:(?:what is |what s |whats )?(?:your )?(?:desired|expected) "
                 rf"(?:hourly {_PAY}|{_PAY} {_HOURLY})"
                 rf"|what (?:hourly (?:wage|rate|pay)|(?:wage|rate|pay)(?= .* {_HOURLY}$)) are you "
                 rf"(?:looking for|seeking|expecting)(?: {_HOURLY})?"
                 r"|hourly (?:pay rate|rate|wage|pay) (?:desired|expected))$")
# The plain question that takes either unit, whole too: "What is your desired salary/hourly rate?" (TJX), "...desired
# base salary or hourly pay rate?" (Five Below), and a question about expectations that then asks for one of the two
# (Marketech). Never the least or the most, one kind of work's, another unit's, or a past job's
_YEARLY_OR_HOURLY = (rf"(?:(?:base |annual )?salary or (?:desired |expected )?hourly {_PAY}"
                     rf"|hourly {_PAY} or (?:desired |expected )?(?:base |annual )?salary)")
_EITHER_ASKED = re.compile(
    rf"(?:(?:what is |what s |whats )?(?:your )?(?:desired|expected) {_YEARLY_OR_HOURLY}"
    r"|what are your (?:salary|compensation|pay) expectations(?: for this (?:position|role|job))? (?:please )?"
    rf"(?:provide|enter|include|state|list) your (?:desired|expected) {_YEARLY_OR_HOURLY})(?: range)?")
# A named day or shift asked on its own (availability): the whole plain question, from its first word to its last, with
# one day, one time of day or one day's time, never two ("Saturdays and Sundays"), a clock time, a night or day shift,
# a weekend, "every", "any" or "if needed"; and always of work ("Are you available on Monday?" may be an interview's
# day, "available overnight" a night away: the review). Matched against the normalised label
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_TIMES = ("morning", "afternoon", "evening", "overnight")
_DAY = rf"(?:{'|'.join(_DAYS)})s?"
_TIME = rf"(?:{'|'.join(_TIMES)})s?"
_AVAILABILITY = (
    r"^(?:(?:are you|will you be|would you be) (?:able|available|willing) to work|(?:can|could) you work)"
    r"(?: (?:on|in the|during the))?"
    rf" (?:{_DAY}(?: {_TIME})?|{_TIME}|(?:(?:the|a|an) )?{_TIME} shifts?)$")


def _availability(prof: Profile, job: dict, label: str = "") -> Any:
    """The availability grid's answer to a named day or time of day: Yes where every time asked about is ticked,
    No where none is, and a grid that says part (or none at all, or is malformed) leaves it to the next rule: asked.
    A day is its morning, afternoon and evening, and No only with nothing ticked on it (a day with its overnight alone
    is asked); a day's overnight is asked too (the night before it, or the night after?)."""
    grid = _availability_grid(prof.get("preferences.availability"))
    asked = norm(label)
    if grid is None or not re.search(_AVAILABILITY, asked):
        return _NOT_ASKED
    day = next((d for d in _DAYS if d in asked), None)  # (the whole question matched: one day and one time at most)
    time = next((t for t in _TIMES if t in asked), None)
    if day and time:
        return _NOT_ASKED if time == "overnight" else "Yes" if time in grid[day] else "No"
    if day:
        return "Yes" if grid[day] >= set(_TIMES[:3]) else "No" if not grid[day] else _NOT_ASKED
    ticked = [time in grid[d] for d in _DAYS]
    return "Yes" if all(ticked) else "No" if not any(ticked) else _NOT_ASKED


_availability.reads_question = True  # type: ignore[attr-defined]

# "Do you have open availability Monday through Sunday?" (the common question open_availability's plain wordings, as
# norm() writes them): the availability grid's answer where the profile has one, so a kept answer never says otherwise
# on the same form (the review of Dec 19)
_OPEN_AVAILABILITY = (
    r"^(?:do you (?:currently )?have|are you (?:able|willing) to (?:offer|give)|can you (?:offer|give))"
    r" (?:an? )?(?:open|full|open and flexible) availability"
    r"(?: (?:monday (?:through |thru |to )?sunday|mon (?:through |thru |to )?sun|7 days a week|seven days a week"
    r"|all week))?$")


def _open_availability(prof: Profile, job: dict, label: str = "") -> Any:
    """Yes where the grid ticks every day's morning, afternoon and evening, No where it leaves any of them out; with no
    grid, the next rule's (the person's kept answer, or asked). Only a question the common question's own pattern takes
    in its words as written (norm() flattens punctuation: "Monday, Sunday" is two days, never the week)."""
    grid = _availability_grid(prof.get("preferences.availability"))
    bank = next((q["match"] for q in config.question_bank() if q.get("id") == "open_availability"), None)
    if grid is None or not bank or not re.search(bank, label or "", re.I):
        return _NOT_ASKED
    return "Yes" if all(grid[d] >= set(_TIMES[:3]) for d in _DAYS) else "No"


_open_availability.reads_question = True  # type: ignore[attr-defined]


def _availability_grid(value: Any) -> dict[str, set[str]] | None:
    """`preferences.availability` as {day: times}, or None where it is no grid: not a mapping, a day or time it doesn't
    know, a value that is no list, or no time ticked anywhere."""
    if not isinstance(value, dict):
        return None
    grid: dict[str, set[str]] = {d: set() for d in _DAYS}
    for day, times in value.items():
        if day not in grid or not isinstance(times, list) or not all(t in _TIMES for t in times):
            return None
        grid[day] = set(times)
    return grid if any(grid.values()) else None


# "What is your major?", and nothing more
_YOUR_MAJOR = r"^what (?:is|was) your (?:college )?(?:major|field of study)$"


# (rule name, label regex, getter, max label length or None, allowed kinds or None)
RULES: list[tuple[str, str, Getter, int | None, set[str] | None]] = [
    ("how_heard", HOW_HEARD, _p("preferences.how_did_you_hear"), None, None),
    ("how_heard", HOW_HEARD_LIST, _p("preferences.how_did_you_hear"), None, _SOURCE_LISTS),
    # two things asked in one box: the person's ("What's your email and phone?" isn't the phone alone)
    ("email_and_phone", r"\be ?mail\b.{0,20}\band\b.{0,20}\b(?:phone|mobile|cell|telephone)\b|"
                        r"\b(?:phone|mobile|cell|telephone)\b.{0,20}\band\b.{0,20}\be ?mail\b",
     _no_answer, 60, {"text", "textarea"}),
    # contact details: short labels only, so long questions that merely mention
    # "state" or "name" don't match
    ("email", r"^(confirm |re ?enter |re ?type |verify )?e ?mail( address)?( again)?$|"
              r"^(your )?email\b|^enter (your )?e ?mail\b|^what(?: is| s) your e ?mail(?: address)?$",
     _p("personal.email"), 45, None),  # "Enter email to start application process" (Qorvo)
    # ("Enter your first name": Dutch Bros' Phenom quick apply, read by its placeholders, live Dec 15; the whole label)
    ("first_name", r"^(legal )?(first|given)( name)?$|^(legal )?first name|^given name|^forename|"
                   r"^enter (your )?(legal )?(first|given) name$",
     _p("personal.first_name"), 45, None),
    ("middle_name", r"^middle (name|initial)", _p("personal.middle_name"), 45, None),
    ("last_name", r"^(legal )?(last|family|sur)( ?name)?$|^(legal )?(last|family) name|^surname|"
                  r"^enter (your )?(legal )?(last|family|sur) ?name$",
     _p("personal.last_name"), 45, None),
    # American Express's Oracle form: "Preferred Full Name", the name the person goes by and their last name
    ("preferred_full_name", r"^preferred full name", _preferred_full_name, 45, None),
    ("preferred_last_name", r"^preferred (last|family|sur) ?name", _p("personal.last_name"), 45, None),
    ("preferred_name", r"^preferred (first )?name|^nick ?name|^known as (first )?name$",
     lambda p, j: p.get("personal.preferred_name") or p.get("personal.first_name"), 45, None),
    ("full_name", r"^(full |legal |your |candidate )?(full )?name$|^full (legal )?name|^legal name",
     _full_name, 45, None),
    ("phone_type", r"phone (device )?type|type of phone",
     lambda p, j: p.get("personal.phone_type", "Mobile"), 45, None),
    # Kforce's Taleo: "Primary Number", a choice of Home, Work or Cellular Phone (live, Oct 2026)
    ("phone_type", r"^primary (phone )?number$", lambda p, j: p.get("personal.phone_type", "Mobile"), 45,
     _YES_NO_KINDS),
    # Dutch Bros' Phenom form: "Device Type", a choice of Mobile or Landline beside the phone's code and number (the
    # live check of Dec 13). Only where every choice is a kind of phone (_phones_to_choose_from): "Mobile" among a
    # laptop and a tablet is a device to work or interview on
    ("phone_type", _DEVICE_TYPE, lambda p, j: p.get("personal.phone_type", "Mobile"), 45, _YES_NO_KINDS),
    # (not "Phone Number (including country code)": that's the number, written with its code)
    ("phone_code", r"^(?!.*\b(number|no|incl|including|with)\b).*\b(country|phone|dial(ing)?) (phone )?code\b",
     _phone_code, 45, None),
    # but the code of the phone number, by its own list (EMD Electronics' "Phone Number Country Code", run 170)
    # (a list's: a box to type in, "Phone Number (Country Code)", is still the number's)
    ("phone_code", r"^((mobile|cell(ular)?|home|primary|contact) )?(tele)?phone (number|no) "
                   r"(country|dial(ing)?|calling) code$", _phone_code, 45,
     {"select", "listbox", "combobox", "radio_group"}),
    ("phone_ext", r"extension", lambda p, j: None, 45, None),
    ("phone", r"phone|mobile|cell|telephone", _phone, 45, {"text", "combobox"}),
    # a longer label that goes on to say how to write it ("Phone Number [must include your location code ...]")
    ("phone", r"^((mobile|cell|home|primary) )?(tele)?phone( number)? (must|should|including|incl|with|format|"
              r"in the format|e g|digits|no spaces)\b", _phone, None, {"text"}),
    # Kforce's Taleo (live, Oct 2026): "Cellular Number Kforce may send non-marketing, employment-related text
    # messages to any number(s) you submit. Reply STOP any time to cancel." is the application's number box
    ("phone", _LONG_PHONE_BOX, _phone, None, {"text"}),
    # Edward Jones' BrassRing (run 86): "... Please enter the phone number you would like to use to receive your code(s)
    # in the field below ... ###-###-####": a box that asks for the person's own phone number in the format it shows,
    # however long its words (only with that format shown: _masked_phone).
    # Not another's ("... of your next of kin"), another kind's ("your work phone number"), a code's the number names,
    # an explanation's, nor one that signs the person up or agrees to texts or automated calls (the review of 0.3.167)
    ("phone", rf"^(?!.*(?:{_PHONE_SIGN_UP}|{_NOT_OWN_PHONE}))"
              r".*\benter (?:the|your|a) (?:(?:best|preferred|primary|contact|daytime) ){0,2}"
              r"(?:tele)?phone number\b(?! (?:of|for)\b)"
              # (a code's or an extension's box the number names, not a number "including country code")
              r"(?! (?:(?!including\b|incl\b|with\b|plus\b)\w+ ){0,2}(?:code|otp|passcode|pin|ext\w*)\b)",
     _masked_phone, None, {"text"}),
    ("address2", _UNIT_BOX, lambda p, j: p.home_address[1], 45, None),
    # ("Full Street Address (ex: 123 Main Street)": Macy's, live Dec 2026)
    ("address1", r"address line 1|^address 1|^street|^full street address( ex .*)?$|^(home |mailing |street )?address$",
     lambda p, j: config.whole_address(*p.home_address), 45, None),
    # (not a city of birth, a hometown, or where a passport or license was issued: the review of Oct 15)
    ("city", r"^(?!(?:preferred|desired) (?:work |job )?(?:location|site)s?\b)"
             r"(?!.*\b(birth|born|hometown|home town|issu\w*|passport|licen[cs]e)\b).*?(?:^city|\btown|location city|"
             r"current city|city of residence|"
             r"^(in )?(what|which) city do you (currently |presently )?(live|reside)( in)?$)",
     _p("personal.address.city"), 45, None),
    ("current_location", r"^where are you (currently |presently )?(located|based|living)$|^(your )?current location$|"
                         r"^where do you (currently |presently )?(live|reside)$", _city_state, 45, None),
    # Oracle's "Zip Code+4" wants the 4-digit extension, not the ZIP: left for the site to fill
    ("postal_ext", r"zip( code)? ?(\+|plus) ?4|^zip ?4$|zip (code )?extension", lambda p, j: None, 45, None),
    ("postal", r"zip|postal|post code|postcode", _p("personal.address.postal_code"), 45, None),
    # (but "County / State" is a state's: Rogers' SuccessFactors lists the states under it, run 56)
    ("county", r"^county(?! (or |and )?state\b)", lambda p, j: county_of(p), 45, None),
    # (not "State your desired salary", "State ID Number" or "Statement of accuracy")
    ("state", r"^state\b(?! (your|id|identification|licen[cs]e|the|any|why|how|what|whether|if|briefly)\b)|province|"
     r"^region|^county (or |and )?state$",
     _state, 45, None),
    # asked as a question, with a note on how to write it (GCU's "In what state do you live? (Please use the state
    # abbreviation format, i.e. AZ)", the full run of Oct 12)
    ("home_state", r"^(in )?(what|which) state do you (currently |presently )?(live|reside)( in)?\b",
     _state, 120, None),
    # the address's country: not "Country of citizenship / birth" (those are other questions)
    ("country", r"^country\b(?!.*\b(citizen|birth|born|nationalit|passport|origin)\w*)",
     _p("personal.address.country"), 45, None),
    # "LinkedIn profile (if you do not have one or if you prefer not to provide one, enter N/A)" (GoDaddy)
    ("linkedin", r"^(your )?linked ?in (profile|url|profile url|address)\b", _p("personal.linkedin_url"), 200,
     {"text", "textarea"}),
    ("linkedin", r"^(?!.*\b(other than|besides|except|excluding|not|beyond) linked ?in).*linked ?in",
     _p("personal.linkedin_url"), 60, {"text", "textarea"}),
    ("github", r"github", _p("personal.github_url"), 45, {"text"}),
    ("website", r"website|portfolio|personal (site|url)|^url$|blog", _p("personal.website"), 45, {"text"}),
    # "Are you currently employed?" (only that: "...by Intel?" asks about one employer): from the work history
    ("employed_now", r"^(are you )?(currently|presently) employed$", _employed_now, 40, None),
    ("current_company", r"(current|most recent|present) (employer|company)",
     _p("experience.current_company"), 60, None),
    ("current_title", r"(current|most recent|present) (job )?(title|position|role)",
     _p("experience.current_title"), 60, None),
    ("total_years", r"^(total )?years of (professional |work )?experience$", _p("experience.total_years"), 60, None),
    ("any_experience", r"^do you have (any )?(previous|prior|past) (work|employment) experience$",
     lambda p, j: "Yes" if p.get("work_history") else None, 60, None),
    # "Do you have a Bachelor's degree?": see _has_degree
    ("has_degree", _DEGREE_ONLY, _has_degree, 200, {"select", "listbox", "combobox", "radio_group"}),
    # (and the current level, the highest had: NNSS's "What is your current level of education?", live run 144)
    ("degree", r"highest (level of )?(education|degree)|(current|present) level of education|"
     r"^(what is )?(your )?level of education$|^degree$|education level", _highest_degree, 80, None),
    ("school", r"^(school|university|college|institution)\b(?!.*\b(licen[cs]\w*|certif\w*|major|degree|gpa|city|state|"
     r"location|country|year|date|address|"
     r"zip|postal|phone|e ?mail|fax|code)\b)",
     _edu("school", "school"), 45, None),
    # (and the whole question "What is your major?", Qorvo's text area: _fits_box)
    ("major", rf"^(major|field of study|discipline|area of study)|{_YOUR_MAJOR}", _edu("major", "major"), 45, None),
    ("gpa", r"^gpa|grade point", _edu("gpa", "gpa"), 45, None),
    # "What is your expected graduation date:" (American Express): one done with school isn't attending
    ("enrolled", r"^are you currently enrolled in an accredited degree program(?: bachelor s master s or phd)?$",
     _enrolled, 100, _YES_NO_KINDS),
    ("expected_grad",
     r"(expected|anticipated|projected) (graduation|completion)|graduation date.{0,20}(expected|anticipated)",
     _expected_graduation, 80, None),
    ("grad_year", r"graduation (year|date)|year of graduation", _graduated, 60, None),
    # (never the signing date's box, nor one for a date to enter: _SIGNING_DATE_NAMED, _DATE_TO_ENTER)
    ("signature", r"(electronic |e )?signature|sign your (full )?name", _full_name, 80, {"text"}),
    # questions (any length)
    # the same facts asked the other way round come first
    # (years of age: never 18 months, hours, credits or years of experience, the review of Oct 15; nor "if under 18,
    # give your date of birth" after the age question, which asks the other way)
    ("over_younger", _OLDER_THAN_THAT, _surely_over_18("Yes"), None, _YES_NO_KINDS),
    ("under_younger", _YOUNGER_THAN_THAT, _surely_over_18("No"), None, _YES_NO_KINDS),
    ("under_18", r"(?<!\bif )(under|less than|below|younger than) (the age of )?(18|eighteen)\b(?! ?(months?|hours?|"
                 r"days?|weeks?|credits?|units?|yrs?|years? (of )?(experience|work|service)))", _UNDER_18, None, None),
    ("over_18", r"(18|eighteen) years(?! (of )?(experience|work|service))|at least (18|eighteen)\b(?! ?(months?|hours?|"
                r"days?|weeks?|credits?|units?|yrs?|years? (of )?(experience|work|service)))|over (the age of )?(18|"
                r"eighteen)\b|\b(18|eighteen) or (older|over)\b|age of 18|legal age", _OVER_18, None, None),
    # Yes means no sponsorship: "…without sponsorship?", "…and do not require sponsorship?"
    # (only filler words between the "no" and the sponsorship: "Please answer yes or no: will
    # you require sponsorship?" asks the other way)
    ("no_sponsorship",
     r"\b(no|not|never|without|free of)( (any|visa|employment|immigration|employer|the|a|in|need|needs|of|"
     r"for|requiring|requirement|h ?1 ?b|work))* sponsor|"
     r"(do not|don t|dont|will not|won t|not|never) (now or in the future |"
     r"currently |ever )?(require|need)\w* .{0,40}sponsor|sponsor\w* (is |are |would be |will be )?(not|never) (be )?"
     r"(required|needed|necessary)|"
     # (the immigration-case wording, negated: "I will not require the employer to commence an immigration case")
     r"\b(no|not|never|without|don t|dont|won t)( now or in the future)? requir\w* .{0,60}\b(commence|start|begin|file|"
     r"initiate)\w* an? (immigration|visa) (case|petition|process)|"
     # (and a visa, negated: "I will not require a visa to work in the United States")
     r"\b(do not|don t|dont|will not|won t|not|never)( now or in the future| currently)? (require|"
     r"need)\w* an? (work )?visa\b",
     _no_sponsorship, None, None),
    # (and in other words: "require <employer> to commence an immigration case in order to employ you",
    # live test 2, issue #112, note 17)
    ("sponsorship", r"(require|need|seek)\w* .{0,40}sponsor|sponsor\w* .{0,40}(require|need)|"
     r"^(visa |employment |immigration )?sponsorship( status| required| needed)?$|"
     r"\brequire\w* .{0,60}\b(commence|start|begin|file|initiate)\w* an? (immigration|visa) (case|petition|process)|"
     # Linde: "Will you now or in the future require a visa to permit you to legally work in the United States?"
     r"\b(require|need)\w* an? (work )?visa (to|in order to) .{0,30}\b(legally work|work (legally |lawfully )?in the "
     r"(u s|us|united states))\b",
     _sponsorship, None, None),
    # the I-9: "Can you provide verification of both your identity and authorization to work in the
    # United States, to the extent required by law?" (Axon)
    # Onto's Workday: "If hired, can you provide proof of eligibility?" (eligibility alone, if hired, is the I-9's)
    ("work_proof", r"^((if|once|when) (you are )?hired |upon hire )?can you (provide|furnish|submit|present) "
                   r"(proof|verification|documentation|documents?) (of|for|showing) "
                   r".{0,40}(authori[sz]ation to work|eligibility to work|employment eligibility|work authori[sz]ation)"
                   r"|^((if|once|when) (you are )?hired |upon hire )can you (provide|furnish|submit|present) "
                   r"(proof|verification|documentation|documents?) (of|for|showing) (your )?eligibility$|"
                   r"^can you (provide|furnish|submit|present) (proof|verification|documentation|documents?) "
                   r"(of|for|showing) (your )?eligibility (upon|if|once|when) (you are )?hired$",
     _work_proof, 200, {"select", "listbox", "combobox", "radio_group"}),
    # "Can you provide proof of U.S. citizenship?" (NNSS's question 2, run 148): a citizen's Yes (_citizenship_proof);
    # after the I-9's, which takes "...proof of U.S. citizenship or eligibility to work?"
    ("citizenship_proof", r"\b(can|could|will|would|are) you (be )?(able to )?(provide|furnish|present|submit|produce|"
                          r"show) (the )?(proof|documentation|documents?|evidence|verification) (of|showing|proving|"
                          r"for) (your )?((u s|us|usa|united states)( of america)? )?citizenship\b",
     _citizenship_proof, None, _YES_NO_KINDS),
    # (a status, in a text box: "Work Authorization Status" is a citizen's "U.S. Citizen", not "Yes, for any employer";
    # any other status the person's to word: the review of Oct 15)
    ("auth_status", r"^(what is )?(your )?(current )?(u s |us )?(work|employment) (authori[sz]ation|eligibility) status"
                    r"( in the (u s|us|united states))?$",
     lambda p, j: "U.S. Citizen" if p.get("work_authorization.us_citizen") is True else None, 80, {"text", "textarea"}),
    ("citizen_or_authorized", _CITIZEN_OR_AUTHORIZED, _citizen_or_authorized, None, _YES_NO_KINDS),
    ("authorized", _AUTHORIZED, _authorized, None, None),
    # Only questions that ask whether you are a U.S. person: export-control wording
    # also comes with other questions, e.g. Micron's "are you a citizen of Cuba, Iran ...?"
    # (never one that leaves them out: "...(not a permanent resident)?", "...(do not include permanent residents)?")
    ("us_person_listed", _US_PERSONS_LISTED, _one_of_the_persons, None, _YES_NO_KINDS),
    ("us_person", r"^(?!.*\b(other than|another country|any (other )?country|foreign)\b)"
     r"(?!.*\b(not|excluding|exclud\w*|except|without)\b( \w+){0,4}? (lawful )?(permanent residen|green card)).*"
     r"(\bu ?s person\b|citizen.{0,80}(permanent resident|green card|refugee|asyl|protected individual))",
     _us_person, None, None),
    # (the country however it's written: "U.S.", "US", "USA"; "us" stands only where the country does, never the
    # pronoun's "join us". Never a question that goes on with "or ..." or "by ...": "Are you a US citizen or do you have
    # authorization to work in the US?" is a permanent resident's Yes, and "...by birth?" the profile doesn't say:
    # the review of Oct 18)
    # (nor one that asks more after it, as written: _asks_more_than_citizenship)
    ("us_citizen",
     r"are you ((currently|presently|now) )?a (u ?s( ?a)?|united states) citizen\b" + _CITIZEN_GOES_ON + "|"
     r"are you ((currently|presently|now) )?a citizen of the (u ?s( ?a)?|united states)( of america)?\b"
     + _CITIZEN_GOES_ON,
     _us_citizen, None, None),
    # "Are you an alien illegally in the United States?", "...admitted under a nonimmigrant visa?" (Axon)
    ("alien", r"^are you an? (illegal )?alien\b",
     lambda p, j: "No" if p.get("work_authorization.us_citizen") is True else None,
     200, {"select", "listbox", "combobox", "radio_group"}),
    # TI: "Do you currently hold an H, L, E, J, or F nonimmigrant visa?" A citizen holds none
    ("visa_holder", r"\b(hold|have) an? .{0,40}non ?immigrant visa|"
     # "Are you currently on an F-1 visa (OPT/CPT)?", "Do you currently hold an H-1B visa?": a citizen holds none
     r"\b(hold|have|holding|on) an? (f ?1|h ?1 ?b|j ?1|l ?1|tn|o ?1|e ?3|h ?4)\b( visa| status)?",
     lambda p, j: "No" if p.get("work_authorization.us_citizen") is True else None, None, None),
    # "What is your current visa status?" among "U.S. Citizen", "H-1B", ...: a citizen's is the citizen one
    # ("Citizenship status" keeps the citizenship rule, from the profile's country)
    ("citizen_status", r"^(what is )?(your )?(current )?(visa|immigration) status$",
     lambda p, j: "U.S. Citizen" if p.get("work_authorization.us_citizen") is True else None, 80, None),
    # ASM's export-control question: "... U.S. Export Administration Regulation (EAR) ... Please, select
    # which option applies to you." among "Citizen or National of the United States", "Alien Authorized
    # to Work", ...: a citizen's is the citizen one
    ("export_status", r"\bexport (control|administration)\b.{0,600}\b(select|choose|indicate|which)\b.{0,40}"
     r"\b(applies|describes|option)\b.{0,20}\b(you|yours?)\b",
     lambda p, j: "U.S. Citizen" if p.get("work_authorization.us_citizen") is True else None, None,
     {"select", "listbox", "combobox", "radio_group"}),
    # (nor, as the U.S. citizen question, one that goes on with "or ..." or "by ...": its country is no answer to it)
    ("citizenship", r"citizenship|country of citizen|are you a (u ?s )?citizen\b" + _CITIZEN_GOES_ON,
     _citizenship, None, None),
    # "Do you currently have a Security Clearance granted by the U.S. Government?" (NNSS's question 9, run 148)
    # (and one naming a level: "Do you hold an active Secret clearance or higher?", "...a TS/SCI clearance?")
    ("clearance_held", r"^(\d+[a-z]? )?(do|are) you (currently |presently |now )?(have|hold|possess|holding|in "
                       r"possession of) (an? |any )?((active|current|valid) )?((u s|us|federal|government|dod|doe|"
                       rf"department of (defense|energy)) ){{0,2}}({_LEVELS_NAMED}( level)?{_OR_HIGHER}? )?(security )?"
                       rf"clearance( (at|of) (the |a )?{_LEVELS_NAMED}( level)?|( with| and)( an?)? sci( eligibility|"
                       rf" access)?)?{_OR_HIGHER}?( (granted|issued) by (the )?((u s|us|united states|federal) )?"
                       r"(government|govt|department of (defense|energy)|dod|doe))?$",
     _clearance_held, 160, _YES_NO_KINDS),
    # (never another question about one, which the clearance held doesn't answer: whether one was ever denied or
    # revoked, held before, could be obtained, needs a polygraph: a profile's false said the person couldn't get one,
    # its true that they'd been denied one, run 148's questions 10 and 11; nor a level its bare true doesn't say, nor
    # when it was active, investigated or adjudicated)
    ("clearance", r"^(?!.*\b(have|had) you\b)(?!.*\b(deni\w*|revok\w*|suspend\w*|obtain\w*|eligib\w*|willing|able|"
                  r"unable|ability|ever|polygraph|poly|reinstat\w*|sponsor\w*|interim|upgrade\w*|within|last|years?|"
                  r"adjudicat\w*|investigat\w*)\b)"
                  r".*(security clearance|active clearance)", _clearance_said, None, None),
    # "do you live nearby or are you willing to relocate?": a local applicant isn't relocating
    ("local_or_relocate", r"(located|live|living|reside|residing|based|commut).{0,60}relocat|"
                          r"relocat.{0,60}(located|live|living|reside|residing|commut)",
     _local_or_relocate, None, None),
    # relocation money, or a role with none: not whether the person would move
    ("relocation_help", r"relocat\w* (assistance|package|benefit|reimburse|support|expense|allowance)|no relocat|"
     r"(assistance|help) .{0,20}relocat|"
     # (needing to move, which being willing to doesn't say: "Do you require relocation?")
     r"\b(?:do|does|will|would) you (?:now )?(?:need|require|have)(?: to| any| a)? (?:be )?relocat|"
     r"^(?:will|would|is|does|do) (?:a )?relocation (?:be )?(?:required|needed|necessary)|"
     r"\bwill you be relocating\b", lambda p, j: None, None, None),
    # a move already under way, or one at the person's own expense: facts or terms the willingness doesn't say ("Are you
    # in the process of relocating to the Phoenix area?", the review of Oct 15)
    ("relocating_now", r"\b(process of|currently|presently|already|now|planning to|plan to|intend(ing)? to) relocat|"
     r"\bare you relocating\b|relocat\w* .{0,25}\b(own|your) (expense|cost)", lambda p, j: None, None, None),
    ("relocate", r"relocat", _relocate, None, None),
    # "Do you currently live in Arizona?" / "...in the Phoenix area?": the profile's address
    ("lives_in", r"^(do|are) you (currently |presently )?(live|living|reside|residing|located|based) in ",
     _lives_in, 100, None),
    # Getting to work, asked on its own ("Do you have reliable transportation to and from work?"): the profile's
    # `transportation`, asked of a list of choices only. Never one asked with a license, a vehicle for the job,
    # insurance or travel ("...and a valid driver's license", "Do you have your own vehicle to make deliveries?"),
    # nor "to travel to work" (the `travel` rule's own exclusion): only the whole plain question, nothing after it. Nor
    # "your own" transportation (a car, mostly), nor a label with a note read out of it (_PLAIN_ONLY)
    ("transportation",
     r"^(?:do you|can you|will you) (?:currently |presently )?(?:have|possess) (?:a |an )?"
     r"(?:reliable|dependable)(?: means of| form of)? (?:transportation|transport)"
     r"(?: (?:to|for) (?:get (?:to )?)?(?:and from )?(?:work|the (?:job|workplace|work ?site|store|location)"
     r"|your (?:job|shifts?)))?(?: on time| every day| daily| regularly)?$",
     _yn("preferences.transportation"), 100, _YES_NO_KINDS),
    # A named day or shift ("Are you available to work Saturday mornings?"): the `availability` grid's, where it says
    # all or none of it (_availability); never a note read out of the label (_PLAIN_ONLY) nor a list's "Yes, any time"
    ("availability", _AVAILABILITY, _availability, 100, _YES_NO_KINDS),
    ("open_availability", _OPEN_AVAILABILITY, _open_availability, 100, _YES_NO_KINDS | {"text"}),
    ("travel", r"travel", _travel, None, None),
    # (whole words: "for more information, call ..." in a veteran notice isn't "on call")
    # (work done before is experience, not the willingness flexible_schedule says: "Have you worked shift work before?")
    ("shift_before",
     r"\b(have|had) you (ever )?(previously )?work\w* (an? |any )?(rotating |night |overnight |weekend |evening "
     r"|graveyard |swing )?(shifts?|shift work|nights|weekends|on ?call)\b|\b(shifts?|nights|weekends|"
     r"on ?call)\b.{0,40}\bbefore$|experience .{0,25}\b(shift work|rotating shifts?|night shifts?)\b",
     lambda p, j: None, None, None),
    ("shift", r"shift work|rotating shift|nights and weekends|work (nights|weekends)|\bon ?call\b",
     _yn("preferences.flexible_schedule"), None, None),
    # "Do you have a valid driver's license?" alone: not its record ("...been revoked or suspended"),
    # a commercial one, or one asked with something else ("...and reliable transportation")
    ("drivers_license", r"^(do you (currently )?(have|hold|possess)|are you in possession of) (a |an )?"
                        r"((current|valid|active|unrestricted)( and| or)? )*(u s |us |state |arizona )?"
                        r"(driver( s|s)?|driving) licen[cs]e( (issued )?in (the u s|"
                        r"the united states|arizona|your state))?$",
     _yn("personal.drivers_license"), 120, None),
    # The hourly pay the person wants (`desired_hourly`), asked of a text or number box: only the plain question, from
    # its first word to its last ("Desired hourly rate", "What is your expected pay rate per hour?", "What hourly wage
    # are you looking for?", "Hourly rate desired"); never worked out from the yearly desired_salary. Anything more or
    # less ("Maximum desired hourly rate", "...for night shift", a past job's, the least they'd take) is hourly_other's:
    # the person's. The common question's pay only after it, and only one that is itself by the hour (_takes_kept_pay)
    ("hourly_pay", _HOURLY_ASKED, _p("preferences.desired_hourly"), 100, {"text", "number"}),
    # Any other question about an hourly figure ("Maximum desired hourly rate", "Desired hourly rate for night shift"):
    # the person's. Never the yearly desired_salary, nor a common question's pay (_LEAVE_IT); it answers nothing
    # (not a figure said beside a question of another kind, "Pay rate is $16 an hour. Are you willing to relocate?":
    # that question keeps its own answer, as before these rules)
    ("hourly_other", rf"(?!(?=.*\d).*\b(?:are|do|did|have|will|would|can|could) you\b)"
                     rf"(?=.*\b{_HOURLY}\b)(?=.*\b(?:rates?|wages?|pay|earnings)\b)",
     lambda p, j: None, None, None),
    # A salary or compensation question that says the job is by the hour (Carvana's "This is an HOURLY position. What is
    # your desired compensation"): never the yearly desired_salary; the common question's pay only where that answer is
    # itself by the hour (resolve_field, _by_the_hour). One that takes either unit, "Desired Salary (hourly or annual)",
    # and a "Salary/Hourly expectations" (_EITHER_UNIT: never "Salary (Hourly) Expectations"), is the yearly one's
    ("hourly_salary", rf"(?!(?=.*\d).*\b(?:are|do|did|have|will|would|can|could) you\b)"
                      rf"(?=.*\b{_HOURLY}\b)"
                      r"(?=^(?!(?:(?:what are )?your )?(?:desired )?salary (?:or|and) hourly expectations?$)"
                      r"(?!.*\b(?:(?:annual|yearly)(?! (?:bonus|review|raise|increase))|"
                      r"annually|(?<!times )(?:per|a) year)\b).*\b(?:salary|compensation)\b)",
     lambda p, j: None, None, None),
    # The hours a week the person wants (`hours_per_week`), asked as how many or as a desired figure: not the hours of
    # a past job ("How many hours per week did you work there?", a bare "Hours per week"), nor a yes or no about the
    # job ("Are you able to work 40 hours per week?"), nor a second job's, a school's or overtime's. Only the whole
    # question, ending at "to work" (or "per week" after it), or the short "Desired hours per week": never a least or a
    # most, a department's, volunteering, weekends, nights or summer alone, a total or more hours on top of a job's
    ("hours_per_week",
     r"^(?!.*\b(?:other|another|second|previous\w*|last|school|class\w*|study\w*|overtime|did|worked|"
     r"(?:current|present) (?:job|employer|position|role)|min\w*|max\w*|department|volunteer\w*|weekends?|"
     r"overnight|summer|remote\w*|training|total|on top|add|reduce|spouse|commut\w*)\b)"
     rf"(?:how many hours (?:per|a|each|every|in a) (?:work ?)?week {_WANTS_TO} to work"
     rf"|how many hours {_WANTS_TO} to work (?:per|a|each|every) week"
     r"|(?:desired|preferred) (?:number of )?(?:work )?hours (?:per|a|each|every) week"
     r"|hours (?:per|a|each|every) week (?:desired|preferred|wanted))$",
     _p("preferences.hours_per_week"), 100, {"text", "number"}),
    # desired_salary is one yearly figure: not an answer to "current salary" or a monthly/hourly rate
    ("other_salary",
     r"(current|last|previous|prior|former|present|most recent|drawn) .{0,25}(salary|compensation|pay\b)"
     r"|(monthly|per month|hourly|per hour|weekly|per week) .{0,25}(salary|compensation|pay\b|wages?|rate)"
     r"|(salary|compensation|pay|wages?)\b.{0,10}\b(per|a|each|every) (week|month)\b"
     # (a statement to sign that mentions pay is no box for a figure: TJX's "READ CAREFULLY BEFORE SIGNING ...")
     r"|\b(i certify|i acknowledge|my signature)\b.*\b(salary|compensation)\b"
     r"|\b(salary|compensation)\b.*\b(i certify|i acknowledge|my signature)\b"
     # (what a past job paid, the other way round: "What was the salary at your previous job?", the review of Oct 15)
     r"|(salary|compensation|pay\b|wages?)\b.{0,20}\b(at|in|from|of|with|for) (your |the |that )?(current|last|"
     r"previous|prior|former|present|most recent) (job|employer|position|role|company|employment)|"
     r"(salary|pay|compensation) history",
     lambda p, j: None, None, None),
    # American Express: "Indicate your highest level of preference by work location:" among its offices
    ("preferred_location", r"^(preferred|desired) (work )?(location|site|city)s?\b|location preference|"
     r"preference (by|for) (work )?location|(which|what) (work )?location (would|do) you prefer",
     lambda p, j: next(iter(_listed(p.get("preferences.locations"))), None), 120, None),
    ("salary", r"salary|compensation|pay (expectation|requirement)|desired pay|expected pay",
     _p("preferences.desired_salary"), None, None),
    ("start_date", r"^date available for work$|start date|available to start|earliest (date|start)|when can you start|"
                   r"notice period|"
                   # to start work, not for an interview
                   r"when (would|could|will) you be available( to (start|begin)| for (work|"
                   r"employment)| if .{0,10}offer\b.*)?$|"
                   r"soonest .{0,30}(start|begin)\b", _p("preferences.earliest_start"), None, None),
    # U.S. federal or military service, ever (NNSS's question 4, run 148): the profile's history, both ways
    # (_us_service); any other question in its words is the background rules' below
    ("us_service", r"\b(federal|(u s|us|united states) government|military|armed (forces|services))\b", _us_service,
     None, _YES_NO_KINDS),
    # background: recurring yes/no questions setup asks once (a "no" answers any wording of them)
    ("dod_employee", r"\b(department of defense|dod)\b.{0,80}\b(employee|employed|employment)|\b(employee|employed) "
     r"(of|by|with) (the )?(u s |us )?(department of defense|dod)\b", _dod_employee, None, _YES_NO_KINDS),
    ("government_employee",
     r"\b(are|were|have) you\b.{0,80}\b(government|federal|state or local|public sector)\b.{0,60}"
     r"\b(employee|employed|official|worker)|\b(employ\w*|work\w*) (by|for) (a |the |any )?(u s |us |federal |state |"
     r"local |city |county )?(government|public agency)\b", _government, None, _YES_NO_KINDS),
    ("relatives_named", r"\brelatives? currently employed\b|\bfamily members currently employed\b",
     _no_relatives_named, None, {"text", "textarea"}),
    ("relatives", r"\b(relatives?|related|(immediate )?family members?|members? of your (immediate )?family|"
     r"immediate family|friends?|spouse|in laws?)\b.{0,80}\b(employ\w*|work\w*)\b|"
     r"\b(employ\w*|work\w*)\b.{0,60}\b(relatives?|family members?)\b", _relatives, None, _YES_NO_KINDS),
    ("restrictive_agreement",
     r"\bnon ?(compet\w*|solicit\w*)\b|restrictive covenant|\bagreements?\b.{0,160}\b(impact|interfere|"
     r"restrict|limit|prevent|prohibit)\w*",
     _restrictive, None,
     _YES_NO_KINDS),
    ("intellectual_property",
     r"\b(own|control|hold)\b.{0,60}\b(intellectual property|patents?|trademarks?|copyrights?)|"
     r"\b(intellectual property|patents?)\b.{0,60}\b(own|interest)", _background("intellectual_property"), None,
     _YES_NO_KINDS),
    ("outside_work", r"\b(secondary|outside|second|additional) (employment|job|business)|\bmoonlight",
     _background("outside_work"), None, _YES_NO_KINDS),
    ("board_member", r"\bboard of (directors|advisors)\b|\bboard member\b|governing body",
     _background("board_member", unless=r"\b(family|relatives?|spouse|friends?)\b"), None,
     _YES_NO_KINDS),
    ("military", r"\b(served|serve|serving|service) in (the |any )?(u s |us )?(military|"
     r"armed forces)|\bmilitary service\b|"
     r"\b(previous|prior|any) (u s |us )?(military|armed forces) (experience|service|background)\b",
     _military, None, _YES_NO_KINDS),
    # (an ID box _resolve_field didn't take as one, a tax ID's "Employee Identification Number (EIN)": left to the
    # person, never this employer's ID nor another rule's answer)
    ("employee_id", r"\b(employee|worker|associate|staff|badge) ?(id|number|no\b|#)|\bwwid\b", _no_answer,
     160, {"text"}),
    ("contracted_here", r"\bhave you ever been a contractor (?:of|for) ", _contracted_here, None, _YES_NO_KINDS),
    ("previous_employee", r"(previously|ever|formerly) (been )?(employed|worked)|former employee|"
     r"have you (ever )?worked (for|at)|worked .{0,40} before|have you (ever )?been hired\b|"
     # ("Are you a former Carvana employee?", whole: the employer's name between the two, never two of them)
     r"^are you an? former (?!.*\b(or|and|not|current)\b)(\w+ ){1,6}(employee|team member)$",
     _previously_employed, None, None),  # (only about this employer: see _previously_employed)
    # working for this employer now, asked of the person ("Are you currently employed by...?", "Are you a current
    # employee of...?", "Current <employer> team member?"): never "now or before" (taken above) or "in the last year",
    # nor "not"; nor a relative's, a household's, someone else's, a referral's or a hiring manager's; nor through an
    # agency or as a contractor; nor a competitor's, a client's, a franchise's, a parent's or an affiliate's (the
    # reviews of 0.3.244). The employer itself is read by _currently_employed
    ("current_employee", r"^(?!.*\b(not|\w+n t|never|or|nor|last|within|recent\w*|past|previous\w*|prior|former\w*|"
                         r"ever|relat\w*|famil\w*|spouse|husband|wife|partner|household|friends?|parents?|child\w*|"
                         r"dependents?|anyone|someone|anybody|somebody|manager|supervisor|referr\w*|refer|agenc\w*|"
                         r"staffing|temp\w*|through|via|contingent|contract\w*|consult\w*|vendors?|suppliers?|"
                         r"competitors?|clients?|customers?|franchis\w*|subsidiar\w*|affiliat\w*)\b)(\d+ )?"
                         r"(((are|do) you (\w+ )?(currently|presently|now)\b|are you (an? |the )?current\b|current\b)"
                         r".*\b(employed|work(ing)? (for|at)|employees?|team members?|associates?|staff members?)\b)",
     _currently_employed, None, _YES_NO_KINDS),
    # voluntary self-identification
    ("sexual_orientation", r"sexual orientation|\blgbt", _p("eeo.sexual_orientation"), None, None),
    ("gender", r"\bgender\b|\bsex\b", _eeo_gender, None, None),
    ("hispanic", r"hispanic|latin[oa]", _p("eeo.hispanic_latino"), None, None),
    ("race", r"\brace\b|ethnicity|ethnic", _p("eeo.race"), None, None),
    ("veteran", r"veteran", _veteran, None, None),
    # self-identification only: "Can you perform the essential functions … with or without
    # accommodation?" and "Do you need an accommodation?" are other questions
    # (nor a disability's benefits, insurance, claims or leave: "Have you received disability benefits?")
    ("disability", r"^(?!.*\b(essential function|accommodat|perform|able to))"
                   r"(?!.*\bdisabilit\w* (benefits?|insurance|claims?|leave|pay(ments)?|compensation|pension)\b)"
                   r"(?!.*\b(benefits?|insurance|claims?|payments?|compensation|pension) (for|from|due to|because of) "
                   r"(a |an |your |any )?disabilit).*disabilit", _eeo_disability, None, None),
    ("pronouns", r"pronoun", _p("personal.pronouns"), None, None),
]


# Questions about the employer asking them: an answer given to one company's isn't another's
_EMPLOYER_SPECIFIC = re.compile(
    r"\b(this|our|the) (company|organi[sz]ation|employer|firm)\b|\bwork(ing)? (here|for us|with us)\b|"
    r"\bjoin(ing)? (us|our)\b|\b(employed|worked|work) (by|for|at|with)\b|\bpreviously (been )?(employed|worked)|"
    r"\bcurrently employed\b|\bwhy (do|would|are) you\b|\binterest(ed)? in (this|our|the)\b|\brelatives?\b|"
    r"\bfamily members?\b|\bsubsidiar|\baffiliate|\bemployees?\b|\b(previously|ever|already) applied\b|"
    r"\bworks? here\b|\breferr(ed|al)\b|\bformer(ly)?\b|\balumni\b|\bcontractor (for|with|at)\b|"
    r"\bthis (opportunity|role|position|job)\b|\bcover letter\b|(?-i:\b(us|our|Our)\b)", re.I)


# A question whose answer is one job's, not the person's everywhere: about this job, its place, its schedule or its
# requisition ("Which location are you applying for?", "Do you meet the qualifications for the position?", "Are you
# authorized to work in the country where the job is located?"). Never merged on the Questions sheet (similar.py)
_ONE_JOB = re.compile(
    r"\b(?:the|this|that)\s+(?:\w+\s+)?(?:job|position|role|posting|opening|vacancy|location|site|shift|schedule|"
    r"opportunity|requisition|department|team|facility|office|country)s?\b|\bapplying\b|\bapplied for\b|"
    r"\brequisition\b|\breq\b|\b(?:job|posting|position) (?:id|number|code|no)\b|"
    r"\bhiring (?:company|organi[sz]ation|firm|employer|manager|team)\b|\bworks? (?:at|for|with|here)\b", re.I)
# A question about getting to, moving to or being at one job's place ("Are you willing to relocate to this location?",
# "Can you commute to our facility?", "Do you live within commuting distance?"), its requisition, or what's applied
# for: a place (or a job) of its own at each employer, so a remembered answer to one is given again at the employer it
# was given for alone (_answer_bank); so is one about one posting's own terms ("Are you able to work the hours listed
# in the posting?", "Can you work the schedule described?"). Narrower than _ONE_JOB: "Are you willing to work the night
# shift?" or "Can you lift 50 pounds as required by the position?" is the person's answer everywhere; a facility named
# in passing ("wear a bunny suit in the facility") is no question about getting there
_PLACE = r"(?:location|site|facility|office|store|branch|plant|campus|work ?site|job ?site|area)s?"
_ONE_PLACE = re.compile(
    r"\b(?:relocat\w*|commut\w*|travel(?:l?ing)? to|mov(?:e|ing) to|live|living|reside|residing|located|"
    r"report(?:ing)? to|work(?:ing)? (?:at|in|from|on ?site at))\b(?:\W+[\w']+){0,6}?\W+(?:this|the|our|that)\s+"
    rf"(?:[\w'-]+\s+)?{_PLACE}\b|\bthis (?:[\w'-]+ )?{_PLACE}\b|\blocation of (?:this|the)\b|\b(?:job|work) location\b|"
    r"\bcommuting distance\b|\bthe commute\b|\bare you local\b|\brequisition\b|\bapplying\b|\bapplied for\b|"
    r"\b(?:listed|described|posted|stated|outlined) in (?:the|this) (?:job )?(?:posting|description)\b|"
    r"\bthe hours listed\b|\bthe schedule (?:described|listed|posted)\b", re.I)
# A number of the person's own that isn't asked as an ID by its words (_asks_an_id): never merged either, and an answer
# to one typed in (anything but a list's choice) is never remembered (kept_for_one_application), never on the "What went
# in" panel (pipeline._kept_out), and one remembered before is an ID (remembered_ids). Written for a label as the page
# gives it ("SS#", "Soc. Sec. No.", "DL #": its marks kept), and the few bare labels a box asking one has ("Driver's
# License", "Social", "ID #", "Military ID"); never a question that only mentions one ("Do you require visa
# sponsorship?", "tin plating", "Passport country", "Military ID holder?", "Social Security Administration experience")
_ID_NUMBER = re.compile(
    r"\bsoc(?:ial)?\.? ?sec(?:urity)?\b(?! administration)|\bssn\b|\bss ?(?:#|no\b|num(?:ber)?\b)|\bsin\b|"
    r"social insurance|\blast (?:four|4)\b(?: digits?)?(?: of)?(?: your)? (?:social|ss)\b|^\W*social\W*$|"
    r"\bpassport (?:id\b|number|no\b|#)|\btax ?payer (?:id\b|identification|number|no\b|#)|"
    r"\btax (?:id|number|identification)|"
    # (an employer's own number for its people is an ID kept at that employer, _asks_an_id's, not an identity number)
    r"(?<!employee )(?<!associate )(?<!worker )(?<!badge )(?<!staff )(?<!personnel )(?<!member )"
    r"\bidentification (?:number|no\b|#)|"
    r"(?:^\W*|\()i?tin\W*(?:$|\)|#|no\b|number)|national (?:id|insurance)|\bnat[’']?l\.? id\b|"
    r"licen[sc]e (?:number|no\b|#)|^\W*(?:driver[’']?s?[’']? licen[sc]e|dl)\W*$|"
    r"\bdl ?(?:#|no\b|num(?:ber)?\b)|\balien (?:registration )?(?:number|no\b|#)|\ba-(?:number|no\b|#)|"
    r"employment authori[sz]ation (?:document|card) (?:number|no\b|#)|\b(?:uscis|green card|permanent resident card|"
    r"i-? ?94|visa|work permit|ead(?: card)?|photo id|military id|dod id) (?:number|no\b|#)|"
    r"^\W*(?:id ?(?:#|no\b|number)|military id|dod id)\W*$|\bstate id\b|\bgovernment[- ]?(?:issued )?id\b", re.I)
# A follow-up, whose meaning is the question before it on that employer's form ("If yes, please explain"). Never merged
_FOLLOW_UP = re.compile(r"^\W*(?:if (?:yes|no|so|other|applicable|not)\b|please (?:explain|specify|describe|elaborate|"
                        r"list|provide)\b|explain\b|specify\b|describe\b|other\b|comments?\b|details?\b|why\b)",
                        re.I)
# A job's own number (its requisition, its job ID, its vacancy's or opening's): one job's, never another's, even at the
# same employer
_JOB_NUMBER = re.compile(r"\brequisition\b|\breq\.? ?(?:id\b|number|no\b|#)|\b(?:job|posting|position) ?(?:id\b|number|"
                         r"code\b|no\b|#)|\b(?:vacancy|opening) ?(?:id\b|number|no\b|#)|\bjob reference\b|"
                         r"\breference (?:number|no\b|#) (?:of|for) (?:the|this) (?:position|job|posting|opening)",
                         re.I)
# A follow-up whose whole label (as norm() writes it) says nothing of its own: it means what the question before it asks
# ("If yes, please explain", "Please specify", "If so, when?", "Explanation", "Date(s)"). One that names a subject
# ("Other certifications", "Please describe your availability", "If applicable, list your professional licenses") asks
# itself, and is remembered as any question
_BARE_FOLLOW_UP = re.compile(
    r"(?:(?:if (?:yes|no|so|other|applicable|not)|if you answered (?:yes|no)(?: (?:above|to (?:the )?(?:above|previous)"
    r"(?: question)?))?|yes|no|other) )?(?:please )?(?:explain(?: why)?|explanation|specify|specify other|describe|"
    r"elaborate|(?:give|provide) (?:an |more |additional |the )?(?:explanation|details)|(?:more |additional )?details|"
    r"list|list them|(?:give|provide) (?:the )?dates?|dates?(?: s)?|(?:give|provide) (?:the )?names?(?: s)?|when|"
    r"where|why(?: not)?|how many(?: years)?|how long|which ones?(?: s)?|reason|when and where|where and when)"
    r"(?: (?:your answer|below|here))?")
# The kinds of box whose answer is a choice of its own list, never typed in (a combobox takes a typed value too)
_PICKED_KINDS = frozenset({"select", "listbox", "radio_group", "checkbox_group", "checkbox", "radio"})


# A question that asks the person whether they want the employer's mail, texts, calls or alerts (Dutch Bros' "Would
# you like to receive emails about future opportunities?", "Would you like to opt-in for SMS?"): never kept, whoever
# answers it. Read by its shape, from its first words (the second review of Dec 16: words found anywhere stopped the
# kept answers to "How did you hear about us?" and "May we contact your current employer?"): an offer put to the
# person ("Would you like", "Do you want", "I agree", "Sign me up"), to receive or join, something sent; or a short
# label that is only the sign-up's name ("Job alerts", "Stay in touch"). Never a question that only names such things.
_SIGN_UP_OFFER = re.compile(
    r"^(?:would you like|do you (?:want|wish|consent|agree)|i (?:would like|want|wish|agree|consent))\b.{0,60}?"
    r"\b(?:receiv\w*|get|be sent|be notified|hear|join|subscrib\w*|opt ?in|sign(?:ed)? up|be added|be contacted)\b"
    r".{0,80}?\b(?:e ?mails?|texts?|sms|messages?|calls?|newsletters?|alerts?|updates|communications?|"
    r"opportunit\w*|talent (?:community|network|pool)|mailing list|marketing|offers|news)\b|"
    r"^(?:please )?(?:sign me up|subscribe me|opt me in|keep me (?:informed|updated|posted))\b|"
    r"^(?:can|may|could) we (?:(?:text|call|e ?mail|message) you|(?:contact|reach) you (?:by|via) (?:text|sms))\b")
_SIGN_UP_NAME = re.compile(
    r"(?:stay in touch|(?:mobile|job|text|sms|e ?mail) alerts?|(?:text message|sms|marketing) (?:consent|opt ?in)|"
    r"(?:join|subscribe to) (?:our|the) (?:mailing list|newsletter|job alerts?|talent (?:community|network|pool))|"
    r"newsletter(?: sign ?up)?)")


def _asks_sign_up(said: str) -> bool:
    """Does this question ask the person whether they want emails, texts, calls, alerts or a newsletter sent to them
    (_SIGN_UP_OFFER, from its first words), or is it only such a sign-up's name (_SIGN_UP_NAME, the whole label)?"""
    words = norm(said)
    return bool(_SIGN_UP_OFFER.search(words) or _SIGN_UP_NAME.fullmatch(words))


# The desk's own No to a sign-up a site won't go on without an answer to (the owner's call, Dec 16;
# settings.decline_sign_ups): the rule's name on a fill, and the kinds of box it is for (a choice picked from a list: a
# ticked box is never the way, and a required sign-up check box stays the person's)
SIGN_UP_DECLINED = "sign_up_declined"
_DECLINABLE_KINDS = frozenset({"radio_group", "select", "listbox"})
# What a plain refusal is, as norm() writes a choice ("No, thank you" -> "no thank you"): a No, with at most a thanks;
# decline; do not send (me); opt out; "I do not wish to receive ...". Nothing else: "No, and unsubscribe me from
# everything", "No, but keep me posted", "Not now", "Maybe later" are no plain No
# What may follow "to receive" in a choice's own words: the mail itself and nothing more (the second review of Dec 16:
# a free tail took "I do not want to receive anything and withdraw" for the plain No)
_MAIL_TAIL = (r"(?: (?:any|these|such|the|your|marketing|promotional|e ?mails?|texts?|text messages?|sms|messages?|"
              r"communications?|newsletters?|job alerts?|alerts?|offers|updates))*")
_PLAIN_NO = re.compile(
    r"no(?: thanks?| thank you)?|(?:i )?decline|(?:do not|don t) send(?: me)?|opt out|"
    rf"i (?:do not|don t) (?:wish|want) to receive{_MAIL_TAIL}")
# The other choice of the two: plainly the Yes. Any third choice, or one that is neither, and which is the question's
# No is unclear: asked (the review of Dec 16: "Refuse", "Prefer not to say", "Cancel my application" beside a No)
_PLAIN_YES = re.compile(r"yes(?: please)?|opt in|subscribe|sign me up|"
                        rf"(?:yes )?i (?:would like|want|wish|agree|consent) to receive{_MAIL_TAIL}")
_PLACEHOLDER_CHOICE = re.compile(r"(?:please )?(?:select|choose)(?: one| an option)?|none selected|")
# What the desk's own No may decline, and nothing else (the review of Dec 16: a sign-up read widely is right for never
# remembering an answer, and wrong for giving one): the thing offered is marketing, a newsletter, job alerts, a talent
# community, or word of future or other openings...
_MARKETING_OFFER = re.compile(
    r"\b(?:marketing|promotion(?:al|s)?|newsletters?|job alerts?|talent (?:community|network|pool)|mailing list|"
    r"(?:future|other|new|upcoming|additional|similar) (?:job |career |employment )?(?:opportunit\w*|openings?|"
    r"positions?|roles?|jobs|vacanc\w*)|career (?:news|events|updates))\b")
# ...and never anything about this application or the job itself, its interviews, offer or papers, or how the employer
# reaches the person at all: a No there could cost them the interview's message or the offer's letter
_ABOUT_THIS_APPLICATION = re.compile(
    r"\b(?:(?:this|your|my|the) (?:job )?application|(?:this|the) (?:position|job|role|opening|vacancy)|"
    r"interview\w*|schedul\w*|status|offer(?: letter| of employment)?s?|recruit\w*|hiring|documents?|"
    r"electronic\w*|e ?sign\w*|e ?delivery|paperless|cop(?:y|ies)|reports?|w ?2|tax\w*|pay\w*|referenc\w*|"
    r"background|onboarding|benefits|candidacy|candidates?|submission|consider\w*|applied|requisition|"
    r"assessments?|results?|next steps?|log ?in|portal|account|shifts?|required|must|withdraw\w*|selected|hired|"
    r"qualif\w*|profile)\b|^(?:can|may|could) we\b")
# ...nor a question turned round, where a No keeps the mail coming ("Would you like to opt out of marketing emails?",
# "Do you want to stop receiving job alerts?"): the second review of Dec 16
_TURNED_ROUND = re.compile(r"\b(?:opt(?:ing)? out|unsubscrib\w*|stop\w*|not|no longer|declin\w*|refus\w*|remov\w*|"
                           r"exclud\w*|fewer|less|instead|cancel\w*|without|never)\b")
# What a sign-up's question may not also be: terms, a privacy notice, an arbitration or waiver, a certification, a
# background check, consent to anything but the mail itself, or a second question
_MORE_THAN_SIGN_UP = re.compile(
    r"\b(?:terms|privacy|policy|policies|conditions|notice|statement|agreement|certif\w*|attest\w*|affirm\w*|"
    r"declare|acknowledg\w*|background|authori[sz]\w*|arbitrat\w*|waiv\w*|accurate|truthful|signature|"
    r"data protection|gdpr|ccpa)\b|\b(?:and|also|plus) (?:do|are|have|will|can|would) you\b")
_NOT_SIGN_UP_KINDS = ("arbitration", "waiver", "at-will", "more than the background check", "their data shared",
                      "their data kept", "profile shown", "cookies")


def plain_refusal(options: Any) -> str | None:
    """The No of a list that offers a plain Yes and a plain No and nothing else (_PLAIN_NO: "No", "No thanks",
    "Decline", "Opt out", "I do not wish to receive ..."; _PLAIN_YES; a "Select one" placeholder beside them is no
    choice), as the list words it; None for any other list: a third choice, two that refuse, or one that is neither,
    and which is the question's No is unclear."""
    choices = [str(o) for o in options or [] if isinstance(o, str) and o.strip()
               and not _PLACEHOLDER_CHOICE.fullmatch(norm(o))]
    if len(choices) != 2:
        return None
    plain = [o for o in choices if _PLAIN_NO.fullmatch(norm(o)) and not _ABOUT_THIS_APPLICATION.search(norm(o))]
    yes = [o for o in choices if _PLAIN_YES.fullmatch(norm(o))]
    return plain[0] if len(plain) == 1 and len(yes) == 1 and plain[0] != yes[0] else None


def _person_answered(f: dict, answered: set[str] | None) -> bool:
    """Did the person answer this box for this application, or was it put to them on its card (`answered`: the keys
    pipeline.question_key and placed_key make)? Then the desk's own No never goes to it."""
    if not answered:
        return False
    label = norm(clean_label(f.get("label") or ""))
    where = f.get("whose") or f.get("section") or ""
    return any(norm(clean_label(f"{w} | {f.get('label') or ''} | {f.get('sublabel') or ''}")) in answered
               for w in (where, f.get("row_key")) if w is not None) or label in answered and not one_entrys(f)


def not_asked(f: dict, asked: dict[str, Any] | None) -> bool:
    """Is this one of several boxes with the same words (`twin`) that the card of this application whose answer to those
    words was remembered didn't ask (`asked`: each such question's key, with the ids of the boxes asked)? That answer
    is never given to it here (_answer_bank): it may be a second language's level, drawn since."""
    ids = (asked or {}).get(norm(clean_label(f.get("label") or "")))
    return ids is not None and bool(f.get("twin")) and str(f.get("id")) not in ids


def declinable_sign_up(f: dict, prof: Profile) -> str | None:
    """The No the desk says for the person to a sign-up question a site won't go on without an answer to
    (settings.decline_sign_ups: the owner's call, Dec 16; the one answer that is neither the profile's nor the
    person's), or None. Only a question that offers marketing, a newsletter, job alerts, a talent community or word of
    future openings (_asks_sign_up and _MARKETING_OFFER), and nothing about this application, its interviews, offer or
    papers (_ABOUT_THIS_APPLICATION), nor terms, a notice, a waiver, a certification or a second question
    (_MORE_THAN_SIGN_UP); in the person's own part of the form (never another person's section); in a box whose answer
    is one choice picked from two (a radio group, a list: plain_refusal), that nothing is chosen in yet and the site
    requires (marked required, or marked invalid by the page after a step didn't save). Never a Yes, and never a
    ticked box; any other is the person's."""
    if not prof.settings.decline_sign_ups or f.get("kind") not in _DECLINABLE_KINDS or f.get("multiple"):
        return None
    if not (f.get("required") or f.get("invalid")) or not is_empty_value(f.get("value")):
        return None
    if anothers_section(f.get("section")):
        return None
    said = _bare_question(str(f.get("label") or ""))
    words = norm(said)
    if not _asks_sign_up(said) or not _MARKETING_OFFER.search(words) or _ABOUT_THIS_APPLICATION.search(words) \
            or _TURNED_ROUND.search(words) \
            or _MORE_THAN_SIGN_UP.search(words) or "?" in said or _never_for_them(said, only=_NOT_SIGN_UP_KINDS):
        return None
    return plain_refusal(f.get("options"))


# A question about one past job, wherever it stands: its row may be one the desk couldn't read as a row
_ONE_PAST_JOB = re.compile(r"reasons? (?:for|of) leaving(?: (?:this )?(?:job|position|employer|company))?|"
                           r"why did you leave(?: (?:this|the) (?:job|position|employer|company))?|"
                           r"(?:immediate |direct )?(?:supervisor|manager)(?: s)?(?: full)? (?:name|title|phone)|"
                           r"may we contact this (?:employer|supervisor|company)")


def kept_for_one_application(label: Any, kind: Any = "text", box: dict | None = None) -> str:
    """Why an answer given on the desk's card to this question is for its application alone, never remembered and never
    given again from memory (_answer_bank: one remembered before is left in answers.yaml, unused), in a few words for
    the card; "" for any other question. A job's own number (_JOB_NUMBER); a choice asking for a sign-up to
    emails, texts or calls (_asks_sign_up: a consent each form asks again); a bare follow-up (_BARE_FOLLOW_UP:
    "If yes, please explain", "Please specify", "If so, when?"), whose meaning is the question before it, which the
    box doesn't carry; an identity number typed in (_ID_NUMBER: a Social Security number, its last four, a
    passport's, an alien registration number), kept no more than a security question's answer is. A yes or no
    about having one, picked from a list, is a question like any other. And, on Phenom's pages (`box`), one past job's
    own question (_ONE_PAST_JOB: "Reason for leaving"), but under a heading of such questions ("Previous Employer
    Questions"), where its answer stays (anothers_section)."""
    said = _bare_question(str(label or ""))
    if _JOB_NUMBER.search(said):
        return "a job's number is that job's alone."
    if _BARE_FOLLOW_UP.fullmatch(norm(said)):
        return "a follow-up means what the question before it asks, on that form."
    if box and box.get("phenom") and _ONE_PAST_JOB.fullmatch(norm(said)) \
            and not _ONE_OF_THEIR_JOBS.search(norm(box.get("section"))):
        return "it's about one past job."
    if kind not in _PICKED_KINDS and _ID_NUMBER.search(said):
        return "an identity number is never kept."
    if kind in _PICKED_KINDS and _asks_sign_up(said):
        return "a sign-up for emails, texts or calls is the person's to give on each form."
    return ""


def no_only_entry(label: Any) -> dict | None:
    """The common question of these words whose Yes is never given from memory (question_bank.yaml's no_only: a felony),
    or None."""
    # (with its "(Required)", "(Yes/No)", star or number before it, it's the same question)
    words = [str(label or ""), re.sub(r"^\s*\(?\d{1,2}[.):]\s*", "", clean_label(str(label or "")))]
    return next((e for e in config.question_bank()
                 if e.get("no_only") and any(re.search(str(e["match"]), w, re.I) for w in words)), None)


def is_a_record(item: dict) -> bool:
    """Is a kept answer one to such a question: from the common questions, or remembered from a card?"""
    return any(e.get("no_only") and e["id"] == item.get("bank") for e in config.question_bank()) \
        or bool(item.get("question")) and no_only_entry(item["question"]) is not None


def _every_record_says_no(prof: Profile) -> bool:
    """Does every answer kept to one say No? One Yes anywhere, and the question is asked."""
    return all(polarity(str(a.get("answer"))) is False for a in _listed(prof.get("answers"))
               if isinstance(a, dict) and a.get("answer") not in (None, "") and is_a_record(a))


def typed_id(field: dict) -> bool:
    """Is this box one an identity number or an ID is typed into (_ID_NUMBER, _asks_an_id; never a list's choice)? The
    person's answer for this application goes in as a secret (Browser.fill's `secret`, as a security answer does): read
    back "(set)", never in a saved page or a picture of it."""
    label = str(field.get("label") or "")
    return field.get("kind") not in _PICKED_KINDS and bool(_ID_NUMBER.search(_bare_question(label))
                                                           or _asks_an_id(label))


# A section that's another person's or thing's (a reference's, an emergency contact's, an employer's, a school's, an
# agency's, a dependent's or a beneficiary's): a bare label under it ("Name", "Phone", "Relationship") is theirs, never
# the person's or another's. Never a block of the employer's questions to the person ("Employer Questions", "Hiring
# manager questions"): the employer is the one asking there
_OTHERS_BLOCK = re.compile(r"\b(?:education|college|universit\w*|school|degrees?|dependents?|beneficiar\w*|guardians?|"
                           r"person to notify|ice contact|witness\w*|co ?signers?)\b")
_ASKING_SECTION = re.compile(r"\b(?:employer|manager)s?\b(?: \w+){0,2} questions?\b|"
                             r"\bquestions? (?:from|by) (?:the |our |your )?(?:hiring )?(?:employer|manager)\b")
# (but a past or present job's employer or manager is another's: "Previous Employer Questions" are about that job)
_ONE_OF_THEIR_JOBS = re.compile(r"\b(?:previous|prior|former|past|current|present|last|most recent) "
                                r"(?:employers?|managers?)\b")


# Another person's part of the form by its name (formjs.WHOSE_JS, which reads a page's headings by the same words)
_SURE_NAME = re.compile(rf"\b(?:{SURE})\b")
_PEOPLES_NAME = re.compile(rf"\b(?:{PEOPLE})\b")
_BESIDE_A_PERSON = frozenset(FILLER.split())
_JOBS_NUMBER = re.compile(NUMBERED, re.I)


# ... of those, who may sign a form themselves (never a reference or an emergency contact: a signature after theirs is
# the applicant's)
_SIGNS_TOO = re.compile(r"^another person\b|\b(?:witness|guardian|parent|spouse|partner)")


def another_persons(section: Any) -> bool:
    """Is a part of the form another person's for sure: by its name alone, before any note ("Spouse's Information",
    "Reference 2 - Former Employer"), or as the form reader says it ("Another person: Recruiter")? Never one with
    another word in its name: that may be the job's title or the employer's ("Emergency Contact Center Agent")."""
    text = str(section or "")
    if _JOBS_NUMBER.search(text):
        return False
    name = norm(re.split(r"\s+-|-\s+|[(\[:;.,\u2013\u2014]", text, maxsplit=1)[0])
    return text.startswith("Another person: ") or bool(_SURE_NAME.search(name)) and all(
        w in _BESIDE_A_PERSON or re.fullmatch(r"\d{1,2}(?:st|nd|rd|th)?|[a-z]", w)
        for w in _SURE_NAME.sub(" ", name).split())


def _named_for_another(raw_label: str) -> re.Match[str] | None:
    """Does a box's own name say it's someone else's ("Doctor's Phone", "Full Name of Parent", "City (guardian)")? Its
    name alone, before a note ("Phone - a recruiter may call"), or a bracket that only says whose."""
    label = clean_label(raw_label)
    name = norm(re.split(r"\s+[-\u2013\u2014]\s+|[(:;.]", label, maxsplit=1)[0])
    whose = re.search(r"\(([^()]*)\)", label)
    return (_PEOPLES_NAME.search(name) if len(name) <= 60 else None) \
        or (re.fullmatch(rf"(?:(?:your|of|the|an?|for) )*(?:{PEOPLE})(?: s)?", norm(whose[1])) if whose else None)


def _section_words(section: Any) -> str:
    """A section's name as norm() writes it, its words split where only their capitals part them (the Venetian's
    "relativesEmployed")."""
    return norm(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(section or "")))


def anothers_section(section: Any) -> bool:
    said = _section_words(section)
    if _ASKING_SECTION.search(said) and not _ONE_OF_THEIR_JOBS.search(said):
        return False
    return bool(_SOMEONE_ELSE.search(said) or _OTHER_PARTY_SECTION.search(said) or _ROLE_SECTION.search(said)
                or _OTHERS_BLOCK.search(said) or another_persons(section))


# What the note after an email box's own name may say for the box still to be the person's own address's, past the
# email rule's length limit: that the address isn't to be one shared with others (Marriott's, live Dec 2026: "Email
# Address - Do not use an email address that is used by other individuals to apply to a job at Marriott (e.g., family
# accounts)."; Fry's, Dec 14: "Avoid using an email address that is associated with a shared account (e.g. family
# accounts)"), or that it is where the employer writes about the application. The note is read whole, against these
# wordings alone, never for a list of refused words: "- of a friend who can vouch for you", "- alternate address we may
# use", "- sign me up for job alerts" each went past such a list (the review of 0.4.53), and each stays asked.
_SHARED_ADDRESS = (r"(?:used by (?:other|another) (?:individuals?|persons?|people|applicants?|candidates?)|"
                   r"(?:that )?you share with (?:others|other people|another person|family(?: members?)?)|"
                   r"shared with (?:others|other people)|family accounts?|shared (?:e ?mail|account)s?|"
                   r"(?:associated|linked) with an? shared (?:e ?mail )?accounts?)")
_SHARED_ACCOUNT_NOTE = re.compile(rf"\b{_SHARED_ADDRESS}\b")
_OWN_EMAIL_NOTE = re.compile(
    rf"(?:please )?(?:do not use|avoid using) an? (?:e ?mail(?: address)?|address)(?: that is| which is)? "
    rf"{_SHARED_ADDRESS}"
    rf"(?: to apply(?: to (?:a job|jobs))?(?: (?:at|with) \w+(?: \w+){{0,3}}?)?)?(?: e g {_SHARED_ADDRESS})?|"
    r"(?:this (?:is|will be) )?used for (?:all )?(?:communications?|correspondence)"
    r"(?: (?:regarding|about) (?:your|this) (?:job )?application)?")
# KPMG's page before its application (live, Dec 25), whole: it asks the email alone
_EMAIL_TO_APPLY = re.compile(
    r"(?:please )?enter your e ?mail(?: address)? to apply(?: this e ?mail will be associated with your account and "
    r"will receive related communications)?(?: edu e ?mails are not permitted)?")


def opens_with_email(label: str) -> bool:
    """Is this the box of a page before the application, its email the account's (_EMAIL_TO_APPLY, its note too)?"""
    said = norm(clean_label(label))
    return _EMAIL_TO_APPLY.fullmatch(said) is not None and "associated with your account" in said


_BARE_EMAIL = re.compile(r"(?:confirm |re ?enter |re ?type |verify )?(?:your )?e ?mail(?: address)?")
# A section that is someone else's by words the older checks leave ("Friend's details", "Co-applicant", "Contact 2",
# "Recruiter", "Father's information": the same review): the long-note path stays out of each
_NOT_THEIR_OWN_SECTION = re.compile(
    r"\b(?:friend|co ?applicant|contact \d+|recruiter|agency|agent|secondary|alternate|other contact|mother|father|"
    r"parent|guardian|partner|sponsor|representative|colleague|co ?worker)s?\b")


# (and a dependent's, a beneficiary's, a witness's or a co-signer's: their own block's contact boxes, the review of
# 0.4.64. With _NOT_THEIR_OWN_SECTION, what the contact rules read as someone else's section too)
_ANOTHERS_DETAILS = re.compile(r"\b(?:dependents?|beneficiar\w*|witness\w*|co ?signers?)\b")


def _plain_email_box(label: str, section: Any, kind: str) -> bool:
    """Is this a text box for the person's own email whose label, after its name (the part before its first dash,
    bracket, colon, comma or semicolon: "Email Address", "Confirm Email Address"), carries a note that only says the
    address is to be the person's alone, or what it's used for (_OWN_EMAIL_NOTE, the whole note: Marriott's, live
    Dec 2026)? Its section is no one else's, and the employer the note names is no other party. The email rule
    answers it past its length limit and past the note's "family" or "other individuals"; every other note is as
    before (a short one the email rule's own, a long one asked)."""
    if kind != "text":
        return False
    head, *rest = re.split(r"\s+[-\u2013\u2014]\s+|[(:,;]", clean_label(label), maxsplit=1)
    note = norm(rest[0]) if rest else ""
    if _EMAIL_TO_APPLY.fullmatch(norm(clean_label(label))):
        note = ""
    elif not _BARE_EMAIL.fullmatch(norm(head)) or not _OWN_EMAIL_NOTE.fullmatch(note):
        return False
    said = norm(section)
    if _SOMEONE_ELSE.search(said) or _OTHER_PARTY_SECTION.search(said) or _ROLE_SECTION.search(said) \
            or _NOT_THEIR_OWN_SECTION.search(said) or anothers_section(section):
        return False
    named = _SHARED_ACCOUNT_NOTE.sub(" ", note)  # (what's left names the employer: "at Marriott", no other party)
    return not (_SOMEONE_ELSE.search(named) or _ROLE_PARTY.search(named) or _OTHER_PARTY_LABEL.search(named))


# (contact rules whose answer is a place or a kind picked from a list, "Region", "Country", "Phone Type": a remembered
# answer to one stays the person's, as before: a Kforce "Closest Metropolitan City" Region given on the card is theirs)
_PLACE_CHOICE_RULES = frozenset({"state", "home_state", "country", "county", "phone_type", "phone_code"})


def _profile_answers_contact(prof: Profile, label: str, field: dict | None, job: dict | None) -> bool | None:
    """Does one of the profile's own contact rules (_CONTACT_RULES: a name, a phone, an email, an address, a city; never
    _PLACE_CHOICE_RULES') answer this box, from a value the profile holds (True), or with nothing there (False)? None
    where none is the box's. Where one is, an answer remembered on the desk's card with no section is never given to it
    where the profile holds the value: the desk asked that bare label ("Phone") on a card only where the profile's rule
    didn't answer it, in someone else's block, before sections were kept. The profile wins. One kept before every save
    said its section (no `section` at all) isn't given to it either way: it's asked. Never a box whose words or section
    are someone else's."""
    said = norm(clean_label(label))
    section = norm((field or {}).get("section"))
    kind = (field or {}).get("kind", "text")
    plain_email = _plain_email_box(label, (field or {}).get("section"), kind)
    if not plain_email and (_SOMEONE_ELSE.search(f"{said} {section}") or _OTHER_PARTY_LABEL.search(said)
                            or _ROLE_PARTY.search(said) or anothers_section((field or {}).get("section"))):
        return None
    for name, pattern, getter, max_len, kinds in RULES:
        if plain_email and name != "email":
            continue  # (a long note's email box is the email rule's alone)
        if not plain_email and (max_len is not None and len(said) > max_len or not re.search(pattern, said)) \
                or (kinds is not None and kind not in kinds):
            continue  # (a long note's email box: _plain_email_box has read its name and its note)
        if name not in _CONTACT_RULES or name in _PLACE_CHOICE_RULES:
            return None  # (the question is another rule's, or a place picked from a list: "Region" is the person's)
        value = getter(prof, job or {}, label) if _reads_question(getter) else getter(prof, job or {})  # type: ignore[call-arg]  # these take the question too
        if value is _NOT_ASKED:
            continue
        return value not in (None, "")
    return None


def _bare_question(text: str) -> str:
    return " ".join(re.sub(r"\(required\)|\*", " ", text or "", flags=re.I).strip(" :?.").split()).lower()


# A question that means something only with the text around it, and the notices whose remembered Yes never goes to
# another employer's by their question alone (issue #112, note 29's review)
_POINTS_AWAY = re.compile(r"\b(?:above|below|following|these|those|this|that|it|them|such|said)\b", re.I)
# (a notice of consent, terms or an attestation by these words; or one of what's never agreed to for the person, by
# never.py's kinds of a sign-up or a consent that a notice's other words don't name in passing: what this list held
# before 0.3.208, a talent community, job alerts, a newsletter, marketing, texts, arbitration, and besides a waiver, the
# terms of employment, a sign-up in so many words, keeping their data and cookies. Not "on-call", "staffing" or
# "notified", nor an employer's offers, affiliates or other openings, which its notice names: the review of 0.3.208)
_NOTICE_OF_CONSENT = re.compile(r"terms|privacy|consent|agree|authori[sz]|acknowledg|certif|attest|signature", re.I)
_CONSENT_KINDS = frozenset({"talent community", "job alerts", JOB_NEWS, "newsletter", "marketing", "texts or calls",
                            "arbitration", "waiver", "at-will", "signs up", "their data kept", "cookies"})


def _notice_of_consent(said: str) -> bool:
    """Is a remembered answer's question, with its notice, a notice of consent, terms or sign-ups (_NOTICE_OF_CONSENT,
    _CONSENT_KINDS), whose Yes never goes to another employer's by its question alone?"""
    return bool(_NOTICE_OF_CONSENT.search(said) or _never_for_them(said, only=_CONSENT_KINDS))


def _answer_bank(prof: Profile, label: str, job: dict | None = None, common: bool = False,
                 field: dict | None = None) -> Answer | None:
    """The person's own answers (answers.yaml, profile.yaml's answers:) to this question; with `common`, only the
    common questions' (the question bank's), which resolve_field tries last. An answer kept for one employer alone
    (`at`: an ID there) is used only on that employer's forms (same_employer_as). A text box asking an ID (_asks_an_id)
    is told by the whole of it, `field` (its section too: employer_id_box): the person's ID at this employer takes only
    an answer kept for this one (`at`, or the employer it was given for: `from`), or one written for every employer that
    says there's none ("N/A") where the profile has no ID for it; another employer's takes no ID kept for an employer
    (_kept_id) and no number written for every employer; someone else's (a referrer's) no ID kept for an employer. A
    list or a tick box whose words mention an ID is answered as any other question."""
    box: list[bool | None] = []  # (employer_id_box of the box asked: read once, where an entry fits a box asking an ID)
    added: list[bool] = []  # (pack_added_employer of this job's employer: read once, for an ID kept)

    def pack_added() -> bool:
        if not added:
            added.append(pack_added_employer((job or {}).get("company")))
        return added[0]

    def kept_for_here(item: dict) -> bool:
        at = str(item.get("at") or "").strip()
        if at and not same_employer_as(at, (job or {}).get("company")):
            return False
        if at and pack_added():
            return False  # (an ID kept for an employer never goes to one only a list-updates pack names)
        # (a text box asking an ID alone: a list or a tick box whose words mention one is answered as any other)
        if (field or {}).get("kind", "text") not in ("text", "textarea") or not _asks_an_id(label):
            return True
        if not box:
            box.append(employer_id_box(field or {"label": label}, job, prof))
        employer = at or str(item.get("from") or "").strip()
        if box[0] is None:
            return not _kept_id(item)
        if box[0] and not id_names_this_employer(field or {"label": label}, job):
            return False  # (one whose words may name another organization's ID: asked, never filled by itself)
        if box[0] and employer:  # (nor one given for an employer, to one only a pack names)
            return same_employer_as(employer, (job or {}).get("company")) and not pack_added()
        if not employer:
            # (one that says there's none, where the profile has no ID for this employer: employee_ids comes first)
            return _says_none(item.get("answer")) and not (box[0] and _employee_id(prof, job or {}))
        return not _kept_id(item)  # (another employer's ID box: never one kept for an employer)
    # (a remembered answer is never given to a job's number, a bare follow-up or an identity number: one kept before
    # this rule stays in the file, unused; nor, where its section or this box's is another person's or thing's, under
    # any section but the one it was remembered under: an emergency contact's phone isn't a reference's)
    once = bool(kept_for_one_application(label, (field or {}).get("kind", "text"), field))
    section = norm((field or {}).get("section"))
    contact: list[bool | None] = []  # (_profile_answers_contact of this box: read once, for an entry with no section)
    from .review_check import agrees_to  # (review_check reads this module)

    def profile_answers() -> bool | None:
        if not contact:
            contact.append(_profile_answers_contact(prof, label, field, job))
        return contact[0]
    if no_only_entry(label) and not _every_record_says_no(prof):
        return None  # (a question whose Yes is asked each time: a No goes in only while nothing kept says otherwise)
    for item in _listed(prof.get("answers")):
        if not isinstance(item, dict) or not item.get("match") or item.get("answer") in (None, ""):
            continue
        if item.get("study"):
            continue  # (a high school's field of study: for a high school's box alone, _high_schools_study)
        if bool(item.get("bank")) != common:
            continue
        # (a how-heard pick is another wording of the general answer, never in place of it: heard_wordings)
        if item.get("question") and not common and _asks_how_heard(label, listed=True) and not _heard_common(item) \
                and _has_general_heard(prof, label, str((field or {}).get("kind") or "text")):
            continue
        # (an answer kept from one job's card, or one that can't be told to be the common question's)
        if not common and not item.get("at") and _asks_how_heard(label, listed=True) and not _heard_common(item):
            if (item := _heard_pick(prof, item, job)) is None:
                continue
        if (said := _for_employer(item.get("answer"), job)) is None:
            continue
        item = {**item, "answer": said}
        if item.get("question") and (once or norm(item.get("section")) != section
                                     and (anothers_section((field or {}).get("section"))
                                          or anothers_section(item.get("section")))):
            continue
        # (nor one remembered from a card of this application to another box with the same words: not_asked)
        if item.get("question") and (field or {}).get("unasked") \
                and _bare_question(str(item["question"])) == _bare_question(label):
            continue
        # (nor one with no section to a box the profile's own contact rule answers from what it holds; nor, kept before
        # every save said its section, to one that rule is for at all: an emergency contact's "Middle name" isn't the
        # person's, whatever the profile holds)
        if item.get("question") and not norm(item.get("section")) and not str(item.get("at") or "").strip() \
                and (profile_answers() or "section" not in item and profile_answers() is not None):
            continue
        if item.get("question"):
            # answered in the Job Desk: that question, worded the same. "I agree" isn't "I agree
            # to binding arbitration", and "Are you currently employed?" isn't "... by ASML?"
            asked = label
            if _bare_question(str(item["question"])) != _bare_question(label):
                # or the question a long label was remembered by (its "core"), when this long label asks the same
                # one: a notice is worded for each employer (issue #112, note 29). Whether it is about the
                # employer is read from that question, not the notice around it ("our Privacy Statement"); a
                # label that asks two things has no one question, and isn't answered from this
                asked = question_core(label)
                if not item.get("core") or _bare_question(asked) != _bare_question(str(item["core"])):
                    continue
                # never a question that only means something with the notice around it ("Do you agree to the
                # terms described above?"), nor a Yes to a notice of consent, terms or sign-ups: another
                # employer's may be an arbitration agreement or a talent community's. A No to one is kept
                if _POINTS_AWAY.search(asked) or (_notice_of_consent(f"{label} {item['question']}")
                                                  and not _NO.match(str(item.get("answer")).strip())):
                    continue
            # (one kept for an employer alone is told by that: kept_for_here)
            # (or about getting to one job's place there, or its requisition: _ONE_PLACE, "Are you willing to relocate
            # to this location?", a place of its own at each employer)
            source = "" if str(item.get("at") or "").strip() else norm(str(item.get("from") or ""))
            if source and not same_employer_as(item.get("from"), (job or {}).get("company")) \
                    and (_EMPLOYER_SPECIFIC.search(asked) or _ONE_PLACE.search(asked) or source in norm(label)
                         or source.split()[0] in norm(item.get("answer")).split()):
                continue  # about the company it was given for, or naming it
        else:
            try:
                fits = re.search(str(item["match"]), label, re.I) is not None
            except re.error:
                fits = str(item["match"]).lower() in label.lower()
            if not fits:
                continue
        if not kept_for_here(item):
            continue  # (an ID kept for another employer, or one kept for none)
        if agrees_to({**(field or {}), "label": (field or {}).get("label") or label}, item.get("answer")):
            continue  # (an agreement the desk never gives: asked each time, whatever was kept before)
        return Answer(item.get("answer"), f"answers[{item['match']}]")
    return None


_NONE_SAID = re.compile(r"(?:n ?a|none|not applicable|nil)")


def _says_none(value: Any) -> bool:
    """An answer that says there's none ("N/A", "None", "Not applicable"), never a number."""
    return bool(_NONE_SAID.fullmatch(norm(value)))


def _kept_id(item: dict) -> bool:
    """Is a remembered answer an ID kept for an employer: one kept for an employer alone (`at`), or given on the desk to
    a question asking the person's own ID at the employer it was given for (`from`: before IDs were kept with `at`)?"""
    if str(item.get("at") or "").strip():
        return True
    return bool(item.get("from")) and employer_id_box({"label": item.get("question") or ""},
                                                      {"company": item.get("from")}) is True


def _left_at_employer(prof: Profile, field: dict, job: dict | None) -> bool:
    """Did the person leave this question, their ID at this employer, empty on an earlier card here with Remember
    ticked (answers.yaml's entry for it `at` this employer with no answer: Desk.answer)? Then it's left empty at this
    employer, never asked again."""
    asked = _bare_question(field.get("label") or "")
    return any(isinstance(item, dict) and item.get("answer") in (None, "") and item.get("question")
               and _bare_question(str(item["question"])) == asked
               and same_employer_as(item.get("at"), (job or {}).get("company"))
               for item in _listed(prof.get("answers")))


def remembered_ids(prof: Profile) -> list[str]:
    """The IDs among the person's remembered answers (answers.yaml's, profile.yaml's), for the scrubbers to take out
    with the profile's employee_ids: each kept for an employer alone (`at`: a text box's ID there), and each other
    answer to a question asking an ID (its words, or a pattern written by hand: "employee\\s*id") that is one, a word
    with a figure in it: never a list's choice ("Yes", "Unknown") nor one that says there's none. An identity number's
    (_ID_NUMBER: a Social Security number, a passport's) is one too: the desk no longer keeps one, but a file may hold
    one kept before."""
    out = []
    for item in _listed(prof.get("answers")):
        said = str(item.get("answer") or "").strip() if isinstance(item, dict) else ""
        if not said or _says_none(said) or polarity(said) is not None:
            continue
        pattern = re.sub(r"\\[sSwWdDbB][*+?]?|[^\w#]+", " ", str(item.get("match") or ""))
        asked = item.get("question") or pattern
        if str(item.get("at") or "").strip() or (_asks_an_id(asked) or _ID_NUMBER.search(str(asked))) \
                and re.search(r"\d", said):
            out.append(said)
    return out


def tailored_document(job: dict, kind: str) -> str | None:
    """A resume, cover letter or reference list ("references") made for this job, in its folder."""
    folder = Path(job["folder"]) if job.get("folder") else None
    stem = kind if kind in ("cover_letter", "references") else "resume"
    if folder and folder.exists():
        for ext in (".pdf", ".docx", ".doc"):
            # resume.pdf, Sam_Rivera_Resume.pdf, Sam_Rivera_Cover_Letter.pdf ...
            # one render_document found too long (its .too-long marker) isn't sent: the default is
            hits = sorted(p for p in folder.glob(f"*{ext}") if p.stem.lower().endswith(stem)
                          and not p.with_suffix(".too-long").exists())
            if hits:
                return str(hits[0])
    return None


def _document(prof: Profile, job: dict, kind: str) -> str | None:
    """Prefer a tailored file in the job's folder, then the profile default."""
    tailored = tailored_document(job, kind)
    if tailored:
        return tailored
    p = expand(prof.get(f"documents.{kind}"))
    return str(p) if p and p.exists() else None


_CHOICE_KINDS = {"select", "listbox", "combobox", "radio_group", "checkbox_group", "checkbox"}
SKIP = "__skip__"  # deliberately left empty, e.g. the end date of a current job
# Legal attestations answered only when the exact choices are known.
_NEEDS_OPTIONS = {"us_person", "us_person_listed", "citizenship", "us_citizen", "clearance", "clearance_held",
                  "citizenship_proof"}
# Questions the profile can't answer honestly (ties to sanctioned countries, dual
# citizenship, export licences). Only the user's own answers bank may answer them.
_NEVER_GUESS = re.compile(r"\b(cuba|iran|north korea|syria|crimea|ofac)\b|\bsanction|\bembargo|denied part"
                          r"|dual (citizen|national)|export licen[cs]")

_ENTRY_SECTIONS = [
    ("education_history", r"education|school|degree"),
    ("work_history", r"experience|employment|work history|position|job"),
]
_WORK_FIELDS = [
    (r"phone|e ?mail|fax|address|zip|postal|supervisor|manager|reference|salary|wage|pay\b|reason|contact", "skip"),
    (r"currently work|current(ly)? (employed|job|position|role)|i work here|present (job|position|employer)",
     "current"),
    (r"title|^position|^role$", "title"),
    (r"company|employer|organi[sz]ation", "company"),
    (r"location|city", "location"),
    (r"description|responsibilit|duties|summary|achievements", "description"),
    (r"^from|start", "start"),
    (r"^to$|^to |end|until", "end"),
]
_EDUCATION_FIELDS = [
    (r"school|university|college|institution", "school"),
    (r"degree|qualification", "degree"),
    (r"field of study|major|discipline|area of study|concentration", "major"),
    (r"gpa|overall result|grade", "gpa"),
    (r"^from|start", "start"),
    (r"^to$|^to |end|graduat|actual or expected", "end"),
]
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def is_present(value: Any) -> bool:
    return str(value or "").strip().lower() in {"present", "current", "now", "ongoing", "today"}


def parse_month_year(value: Any) -> tuple[str | None, str | None]:
    """'2021-03', '03/2021', 'Mar 2021', 2021 -> ('03', '2021'); month may be None."""
    s = str(value or "").strip().lower()
    if m := re.match(r"^(\d{4})[-/.](\d{1,2})\b", s):
        return f"{int(m.group(2)):02d}", m.group(1)
    if m := re.match(r"^(\d{1,2})[-/.](\d{4})$", s):
        return f"{int(m.group(1)):02d}", m.group(2)
    if m := re.match(r"^([a-z]{3})[a-z]*\.? (\d{4})$", s):
        month = _MONTHS.get(m.group(1))
        return (f"{month:02d}" if month else None), m.group(2)
    if m := re.match(r"^(\d{4})$", s):
        return None, m.group(1)
    return None, None


# A whole date as a person writes one, the month and the day first as in the US
_WHOLE_DATES = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y", "%m.%d.%Y", "%B %d %Y", "%b %d %Y",
                "%d %B %Y", "%d %b %Y", "%d-%b-%Y", "%d-%B-%Y")
# (a date's weekday, which a calendar's box may write before it: "Mon Jan 04 2027")
_WEEKDAY = re.compile(r"^(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\.?,? (?=\S)", re.I)


def _month_as_said(text: str) -> str:
    """A month of a year with a space or a hyphen between, as parse_month_year reads one ("May-2022", "05 2022")."""
    if m := re.fullmatch(r"(?:([A-Za-z]+)[ -]|(\d{1,2})[-/. ])(\d{4})", text):
        return f"{m[1]} {m[3]}" if m[1] else f"{m[2]}/{m[3]}"
    return text


def _phenoms_date(value: Any) -> str:
    """The date one of Phenom's boxes shows, as month_and_year reads one: its weekday left out ("Mon Jan 04 2027")."""
    return _month_as_said(_WEEKDAY.sub("", " ".join(str(value if value is not None else "").split())))


def parse_date(value: Any, form: str = "") -> tuple[int, int, int | None] | None:
    """A date written any usual way, as (year, month, day): "1/4/2027", "January 4, 2027", "2027-01-04", or a month
    of a year alone (day None: "05/2022", "May 2022"). `form` is the box's own order, tried first (a DD/MM box's).
    None for words that are no date and for a year alone: a month is never made up. None for a two-digit year
    ("5/12/65"): which century it is isn't known, and a date box would take 2065."""
    text = _WEEKDAY.sub("", re.sub(r"\s+", " ", str(value or "").replace(",", " ")).strip())
    text = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", re.sub(r"\bsept\b\.?", "Sep", text, flags=re.I), flags=re.I)
    text = re.sub(r"(?<=[A-Za-z])\.", "", text)
    for each in ((form,) if form else ()) + _WHOLE_DATES:
        if "%d" not in each:
            continue
        with contextlib.suppress(ValueError):
            day = datetime.strptime(text, each.replace(",", "")).date()
            return day.year, day.month, day.day
    text = _month_as_said(text)
    month, year = parse_month_year(text)
    if month and year and 1 <= int(month) <= 12 and re.fullmatch(r"[A-Za-z]+ \d{4}|\d+[-/.]\d+", text):
        return int(year), int(month), None
    return None


# A whole date with its day, the month first ("03/01/2021") or in words ("March 1, 2021", "1 March 2021", "01-Mar-2021")
_DAY_DATE = re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})")
_NAMED_DATE = re.compile(r"(?:\d{1,2}(?:st|nd|rd|th)?[\s.-]+)?([a-z]{3,9})\.?,?[\s.-]+(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?"
                         r"(\d{4})")
_MONTH_NAMES = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                "november", "december")


def month_named(value: Any) -> int | None:
    """The month a box for a month alone shows, as a number: by its name or the letters it begins with ("Mar",
    "Sept"), its number ("3", "03"), or both ("03 - March"). None for anything else, or for two."""
    words = re.findall(r"[a-z]+|\d+", str(value if value is not None else "").lower())
    found = {int(w) if w.isdigit() and 1 <= int(w) <= 12 else next(
        (n for n, name in enumerate(_MONTH_NAMES, 1) if len(w) >= 3 and name.startswith(w)), 0) for w in words}
    return found.pop() if len(found) == 1 and 0 not in found else None


def month_and_year(value: Any) -> tuple[int | None, int | None]:
    """A date as the profile or a page writes it, its month (None where it gives none) and its year: each way
    parse_month_year reads, and one with its day ("03/01/2021", "March 1, 2021", "1 Mar 2021"). (None, None) for
    anything else."""
    said = " ".join(str(value if value is not None else "").lower().split())
    month, year = parse_month_year(said)
    if year:
        return (int(month), int(year)) if month and 1 <= int(month) <= 12 else (None, None if month else int(year))
    if m := _DAY_DATE.fullmatch(said):  # (the day first only where the first can't be a month)
        at = int(m[1]) if int(m[1]) <= 12 else int(m[2])
        return (at, int(m[3])) if 1 <= at <= 12 else (None, None)
    if (m := _NAMED_DATE.fullmatch(said)) and (named := month_named(m[1])):
        return named, int(m[2])
    return None, None


def _date_part(field: dict) -> str:
    """The part of a date a box takes ("month", "year", "day"), by its sublabel or its label; "" for the whole of it."""
    sub = norm(field.get("sublabel"))
    if not sub:  # "Start date year", "End date month"
        label = norm(clean_label(field.get("label") or ""))
        sub = "year" if re.search(r"\byear\b", label) else "month" if re.search(r"\bmonth\b", label) else ""
    return sub


def _date_value(field: dict, value: Any) -> str | None:
    month, year = parse_month_year(value)
    if not year:
        return None
    sub = _date_part(field)
    if sub == "month":
        return month
    if sub == "year":
        return year
    if sub == "day":
        return None
    if field.get("input_type") in ("month", "date"):  # (a month the profile doesn't give is asked, never made up)
        day = "-01" if field["input_type"] == "date" else ""
        return f"{year}-{month}{day}" if month else None
    return f"{month}/{year}" if month else year


# Other ways a job's dates get written: start_date / end_date, from / to, or one span
_START_KEYS = ("start", "start_date", "from", "started")
_END_KEYS = ("end", "end_date", "to", "ended")
_SPAN = re.compile(r"\s+(?:-|to|until)\s+|\s*[\u2013\u2014]\s*", re.I)


def _split_span(span: str) -> list[str]:
    """"Mar 2019 - Jun 2021" or "Mar 2019-Jun 2021" in two; ISO "2019-03" stays one date."""
    parts = _SPAN.split(span, maxsplit=1)
    if len(parts) == 2:
        return [p.strip() for p in parts]
    for m in re.finditer(r"-", span):
        left, right = span[:m.start()].strip(), span[m.end():].strip()
        if parse_month_year(left)[1] and (parse_month_year(right)[1] or is_present(right)):
            return [left, right]
    return [span]


def _from_parts(entry: dict, which: str) -> Any:
    """start_year with start_month (03, "Mar"), as one date."""
    year, month = entry.get(f"{which}_year"), entry.get(f"{which}_month")
    if year in (None, ""):
        return None
    if month in (None, ""):
        return str(year)
    return f"{year}-{int(month):02d}" if str(month).strip().isdigit() else f"{month} {year}"


def entry_dates(entry: dict) -> tuple[Any, Any]:
    """A job's (or school's) start and end as written: `start` and `end`, else start_date /
    end_date or from / to, else a `dates` span ("Mar 2019 - Jun 2021", "2019 \u2013 Present")."""
    start = next((entry[k] for k in _START_KEYS if entry.get(k) not in (None, "")), None)
    end = next((entry[k] for k in _END_KEYS if entry.get(k) not in (None, "")), None)
    start = start if start is not None else _from_parts(entry, "start")
    end = end if end is not None else _from_parts(entry, "end")
    span = next((entry[k] for k in ("dates", "date", "period", "years") if isinstance(entry.get(k), str)), "").strip()
    if span and (start is None or end is None):
        parts = _split_span(span)
        if len(parts) == 2:
            start = start if start is not None else parts[0]
            end = end if end is not None else parts[1]
    return start, end


def still_held(entry: dict) -> bool:
    """Does the profile say this job is still held (or this school still attended)?"""
    return is_present(entry_dates(entry)[1]) or entry.get("current") is True


def _entry_name(entry: dict) -> str:
    title, company = str(entry.get("title") or "").strip(), str(entry.get("company") or "").strip()
    return f"{title} at {company}" if title and company else title or company or "a job with no title"


def undated_jobs(prof: Profile) -> list[str]:
    """The jobs in work_history without a start month and year, or (unless they're still held)
    an end month and year: Workday asks for both, for every job."""
    out = []
    for entry in profile_entries(prof, "work_history"):
        start, end = entry_dates(entry)
        current = is_present(end) or entry.get("current") is True
        if not all(parse_month_year(start)) or not current and not all(parse_month_year(end)):
            out.append(_entry_name(entry))
    return out


def held_job_of(prof: Profile, company: str, start: str) -> tuple[dict | None, bool]:
    """For a saved card of a job (its company and start, as the card has them): the profile's entry for the job the
    person still holds that the card is, where that's certain (that employer's by the test _entry_blocks uses, exactly
    one of the employer's entries still held, its start month and year the card's, and no other entry there starting
    the same month), else None; and whether the card may be a job still held (its company and start are a held entry's),
    so an end date shown on it may be wrong."""
    month, year = parse_month_year(start)
    if not month or not year or not company.strip():
        return None, False
    there = [e for e in profile_entries(prof, "work_history")
             if choose_option(str(e.get("company") or ""), [company], names=True) is not None]
    held = [e for e in there if is_present(entry_dates(e)[1]) or e.get("current") is True]
    began = [e for e in there if parse_month_year(entry_dates(e)[0]) == (month, year)]
    may = any(e in held for e in began)
    return (held[0] if may and len(held) == 1 and len(began) == 1 else None), may


def profile_entries(prof: Profile, key: str) -> list[dict]:
    entries = [e for e in _listed(prof.get(key)) if isinstance(e, dict)]
    if not entries and key == "education_history" and prof.get("education.school"):
        entries = [{
            "school": prof.get("education.school"), "degree": prof.get("education.highest_degree"),
            "major": prof.get("education.major"), "gpa": prof.get("education.gpa"),
            "end": prof.get("education.graduation_year"),
        }]
    return entries


# On Phenom's pages, a heading that ends in a number and names no block of the person's: the opening's own, or a set of
# questions
_NO_BLOCK = re.compile(r"\b(?:questions?|questionnaire|application|requirements?|requisition|specific|eligibility|"
                       r"screening)\b")
# ...and one whose number may be the form's step, not the job's or school's ("Employment History - Page 2")
_A_STEPS_NUMBER = re.compile(r"\b(?:step|page)\b")


def _numbered_block(field: dict) -> tuple[str, int] | None:
    """The profile's list a numbered block's boxes are from ("Work Experience 2": work_history), and its number. On
    Phenom's pages it is one or two digits after the block's name ("Education 1 of 2" is the first), never "Job 123456"
    nor "Job Specific Questions 1" (_NO_BLOCK), and 0 where it may be a step's: whose entry it is isn't known, so its
    boxes are asked."""
    said, phenom = norm(field.get("section")), field.get("phenom")
    if not (m := re.search(r"(?<!\d)(\d{1,2})(?: of \d{1,2})?$" if phenom else r"(\d+)$", said)) \
            or phenom and _NO_BLOCK.search(said):
        return None
    key = next((key for key, pattern in _ENTRY_SECTIONS if re.search(pattern, said)), None)
    return (key, 0 if phenom and _A_STEPS_NUMBER.search(said) else int(m.group(1))) if key else None


def _entry_attr(field: dict, key: str) -> str | None:
    """What of a job or a school a box asks for, by its label ("company", "start"; "skip" for what the profile doesn't
    hold, an employer's phone), or None."""
    label = norm(clean_label(field.get("label") or ""))
    return next((a for pattern, a in (_WORK_FIELDS if key == "work_history" else _EDUCATION_FIELDS)
                 if re.search(pattern, label)), None)


def _entry_slot(field: dict, prof: Profile) -> tuple[str, int, list[dict], str | None] | None:
    """For a field inside a numbered block like "Work Experience 2": the profile list it's from
    (work_history, education_history), the block's number, that list's entries, and the entry's
    attribute it asks for (None when it's none of them: "Hours per week")."""
    block = _numbered_block(field)
    if block is None:
        return None
    key, n = block
    attr = _entry_attr(field, key)
    if n == 0 and attr is None and field.get("phenom"):
        return None  # (a step's other questions are the page's own)
    entries = profile_entries(prof, key)
    if attr == "major" and key == "education_history" and (shown := field.get("school_shown")):
        # (the block's School box says which school it is, whatever its number: none of the profile's, or several with
        # more than one major, ask; the one school of a profile is the first block's, however the site writes its name)
        at = [i for i, e in enumerate(entries, 1)
              if e.get("school") and choose_option(str(e["school"]), [str(shown)], names=True) is not None]
        same = len({norm(entries[i - 1].get("major")) for i in at}) == 1
        only = not at and n == len(entries) == 1 and not re.search(r"\bhigh school\b|\bged\b", norm(str(shown)))
        n = at[0] if len(at) == 1 else n if same and n in at or only \
            else at[0] if same else 0
    return key, n, entries, attr


# A School box that names no school: its block's number still says which is meant
_SCHOOL_NOT_LISTED = re.compile(r"(?:(?:my )?(?:school|university|college|institution) (?:is )?)?"
                                r"(?:not (?:listed|found|(?:in|on) (?:the )?list)|unlisted|other)"
                                r"(?: (?:school|university|college))?(?: (?:school )?not listed)?"
                                r"|none of the above|n a|not applicable")


def with_schools(fields: list[dict]) -> list[dict]:
    """The page's boxes, each school block's field-of-study box told which school the block's own School box shows
    already (`school_shown`: a site may list schools in another order than the profile)."""
    def of_school(f: dict, attr: str) -> bool:
        block = None if f.get("phenom") else _numbered_block(f)
        return block is not None and block[0] == "education_history" and _entry_attr(f, block[0]) == attr

    shown = {str(f["section"]): str(f["value"]) for f in reversed(fields)
             if f.get("kind") in ("text", "combobox", "listbox", "select") and of_school(f, "school")
             and not re.search(r"\b(?:type|kind|city|state|location|address|country|phone|graduate[d]?|attended)\b",
                               norm(clean_label(f.get("label") or "")))
             and not is_empty_value(f.get("value")) and norm(f["value"]) not in _UNLISTED_SCHOOL
             and not _SCHOOL_NOT_LISTED.fullmatch(norm(str(f["value"])))}
    return [{**f, "school_shown": shown[str(f["section"])]} if of_school(f, "major") and str(f["section"]) in shown
            else f for f in fields]


def held_jobs_end(field: dict, prof: Profile) -> bool:
    """Is this the end date, on one of Phenom's pages, of a job the profile says is still held?"""
    slot = _entry_slot(field, prof) if field.get("phenom") else None
    return slot is not None and slot[0] == "work_history" and slot[3] == "end" and 0 < slot[1] <= len(slot[2]) \
        and still_held(slot[2][slot[1] - 1])


# A high school's field of study, its box's whole name ("Area of Study", "Major", "Field of study"), and a part of the
# form that is about the high school by its name
_STUDY_ASKED = re.compile(r"(?:your )?(?:major|area of study|field of study)(?: (?:or )?(?:major|area of study|"
                          r"field of study))*")
_HIGH_SCHOOL_PART = re.compile(r"(?:your )?(?:high school|secondary (?:school|education)|ged)"
                               r"(?: (?:or )?(?:ged|equivalent|equivalency|education|information|details|history|"
                               r"diploma))*(?: \d)?")
# ...and the plain names of a school's numbered block ("Education 2", "School History 1"), whose number says which of
# the profile's schools it is: never "Graduate School 2" or "Vocational School 2"
_SCHOOLS_BLOCK = re.compile(r"(?:(?:your )?(?:education(?:al)?|academic|schools?|history|background|details|"
                            r"information|entry|of) ?)+\d+")


def high_school_study(field: dict, prof: Profile) -> bool:
    """Is this a text box for the field of study of the person's high school (or GED): under a part of the form named
    for it, or in the block of a school the profile says is one? Never on Phenom's pages (their rows' answers are each
    application's own), nor another person's."""
    if field.get("phenom") or field.get("whose") or field.get("kind", "text") not in ("text", "textarea") \
            or not _STUDY_ASKED.fullmatch(norm(clean_label(field.get("label") or ""))):
        return False
    if _HIGH_SCHOOL_PART.fullmatch(norm(field.get("section"))):
        return True
    slot = _entry_slot(field, prof)
    return slot is not None and slot[0] == "education_history" and 0 < slot[1] <= len(slot[2]) \
        and _SCHOOLS_BLOCK.fullmatch(norm(field.get("section"))) is not None \
        and degree_key(str(slot[2][slot[1] - 1].get("degree") or "")) == "high_school"


def _high_schools_study(field: dict, prof: Profile, job: dict) -> Answer | None:
    """The high school's field of study: the profile's for that school, else what the person answered for a high school
    before (answers.yaml's `study`), else None, asked. Never education.major, which may be a college's."""
    slot = _entry_slot(field, prof)
    if field.get("school_shown") and slot is not None and slot[1] == 0:
        return None  # (its block shows a school that is none of the profile's, or may be several)
    schools = [e for e in profile_entries(prof, "education_history")
               if degree_key(str(e.get("degree") or "")) == "high_school"]
    if slot is not None and 0 < slot[1] <= len(slot[2]) and slot[2][slot[1] - 1] in schools:
        rule, mine = f"education_history[{slot[1]}].major", [slot[2][slot[1] - 1]]
    else:
        rule, mine = "major", schools if len(schools) == 1 else []
    if mine and (said := str(mine[0].get("major") or "").strip()):
        return Answer(said, rule)
    for item in _listed(prof.get("answers")):
        if isinstance(item, dict) and item.get("study") == "high_school" and item.get("match") \
                and (kept := _for_employer(item.get("answer"), job)) not in (None, ""):
            return Answer(kept, f"answers[{item['match']}]")
    # (an answer given before these were kept as the high school's, under this very part of the form, where the part's
    # name says high school: "Education 2" may have been a college's)
    if _HIGH_SCHOOL_PART.fullmatch(norm(field.get("section"))):
        # (only one kept with its part: one written by hand has none, and may be a college's)
        kept_there = [i for i in _listed(prof.get("answers")) if isinstance(i, dict) and i.get("section")]
        return _answer_bank(Profile({**prof.data, "answers": kept_there}),
                            str(field.get("label") or ""), job, field=field)
    return None


# "Please indicate your age below", its whole name
_AGE_ASKED = re.compile(
    r"(?:(?:please )?(?:indicate|select|confirm|specify|choose|state) (?:your )?age|(?:what is )?your age|age)"
    r"(?: (?:range|group))?(?: (?:below|from the (?:list|options)(?: below)?))?")
# a part of the form that is the applicant's own: never "Patients", "Equipment", "Child 1"
_AGE_PART = re.compile(r"(?=.*\b(?:personal|general|application|eligibility|screening|questions?)\b)"
                       r"(?:(?:your|my|personal|applicant|candidate|general|additional|application|eligibility|pre|"
                       r"screening|information|info|details|data|questions?|questionnaire) ?)+")
_AGE_OR_OLDER = re.compile(r"(?:yes )?(?:i am |i m )?(?:(?:at least|over) (\d\d)(?: years)?(?: of age| old)?|"
                           r"(\d\d)(?: years)?(?: of age| old)?(?: or| and)? (?:older|over|above)|(\d\d) ?plus)")
_AGE_UNDER = re.compile(r"(?:no )?(?:i am |i m )?(?:under|younger than|less than) (?:the age of )?(\d\d)"
                        r"(?: years)?(?: of age| old)?")
_AGE_BAND = re.compile(r"(\d\d) ?(?:to )?(\d\d)(?: years)?(?: of age| old)?")
_NO_AGE_SAID = re.compile(r"(?:select(?: one| an option)?|(?:please )?select|choose(?: one)?|"
                          r"(?:i )?(?:prefer|choose|wish) not (?:to )?(?:say|answer|disclose)|decline to \w+)?")


def _age_choice(field: dict, prof: Profile) -> str | None:
    """The one choice of an age list that over_18 and over_21 make certainly true: "18 or older", "21+", "Under 18".
    Of several such "or older" ones, all true, the one that says most. Never a band, and none where a choice can't be
    read: asked."""
    if field.get("kind") not in _CHOICE_KINDS - {"checkbox", "checkbox_group"} \
            or field.get("whose") \
            or (part := norm(field.get("section"))) and not _AGE_PART.fullmatch(part) \
            or not _AGE_ASKED.fullmatch(norm(clean_label(field.get("label") or ""))):
        return None
    over_18 = _fact(prof, "work_authorization.over_18")
    over_21 = _fact(prof, "work_authorization.over_21")
    least = 21 if over_21 is True else 18 if over_18 is True else 0
    below = 18 if over_18 is False else 21 if over_21 is False else 999
    older: dict[int, str] = {}
    under: list[str] = []
    for option in field.get("options") or []:
        said = norm(str(option).replace("+", " plus "))
        if m := _AGE_OR_OLDER.fullmatch(said):
            age = int(next(g for g in m.groups() if g))
            if least >= age:
                older[age] = str(option)
        elif m := _AGE_UNDER.fullmatch(said):
            if below <= int(m[1]):
                under.append(str(option))
        elif not (_AGE_BAND.fullmatch(said) or _NO_AGE_SAID.fullmatch(said)):
            return None
    if older and not under:
        return older[max(older)]
    return under[0] if len(under) == 1 and not older else None


def suggested_no(field: dict, prof: Profile, job: dict) -> str | None:
    """"Have you ever worked for <this employer> or any of its subsidiaries or affiliates?", asked (the profile can't
    know them): the box's own "No", offered on the card for the person to press, where the profile says no job was
    through an agency, doesn't say its list of employers is partial, names employers, and none of them, nor a placement,
    is or may be this one or a related one, which it names nowhere else. Never chosen or sent by
    itself, and for no wider a question."""
    company = str(job.get("company") or "")
    names = [n for n in (norm(re.sub(r"\([^)]*\)", " ", company)), norm(company), *employer_aliases(company)) if n]
    if not names:
        return None
    name = f"(?:the )?(?:{'|'.join(map(re.escape, names))})"
    kin = r"(?:subsidiar(?:y|ies)|affiliates?|affiliated compan(?:y|ies))"
    asked = (rf"(?:have you ever|have you|are you currently or have you ever) (?:previously )?(?:been )?"
             rf"(?:worked|employed) (?:for|at|by) {name}(?: (?:inc|llc|corp|corporation|company))?"
             rf"(?: (?:(?:or|and|of|any|one|its|their|the) )*{kin})+(?: (?:before|previously|in the past))?")
    if not re.fullmatch(asked, norm(clean_label(field.get("label") or ""))):
        return None
    past = [norm(c) for c in _profile_employers(prof) if c]
    placed = _placements(prof)
    keys = {_employer_key(a) for a in names}
    if not past or _fact(prof, "history.agency_or_contract_work") is not False \
            or _fact(prof, "history.all_employers_listed") is False \
            or placed is None and prof.get("history.agency_placements") not in (None, "", []) \
            or _may_be_placed(prof, company) or _named_in_profile(prof, company) \
            or any(_may_be_employer(c, r) for r in employer_related(company) for c in [*past, *(placed or [])]) \
            or any(_may_be_employer(c, norm(company)) or _employer_key(c) in keys
                   or any(re.search(rf"\b{re.escape(n)}\b", c) for n in names) for c in past):
        return None
    if field.get("kind") in ("text", "textarea"):
        return "No"
    return next((str(o) for o in field.get("options") or [] if norm(o) == "no"), None)


def one_entrys(field: dict) -> bool:
    """Is this box about one job or one school of the person's on one of Phenom's forms (a block or row of its own:
    "Work Experience 2", or one the profile doesn't have, `whose`)? The person's answer to it is that one's alone: used
    in this application, never remembered, and never given to any other box by its words."""
    if field.get("whose"):
        return True
    block = _numbered_block(field) if field.get("phenom") else None
    return block is not None and (block[1] > 0 or _entry_attr(field, block[0]) is not None)


def named_by_its_choices(field: dict) -> bool:
    """Is this a group of ticks whose name is only its choices ("Yes / No"), the page having none for it but a button's
    words, and too much above it to be a name? The desk doesn't know what it asks: another by that name is another
    question, so the person's answer to it is for this application alone, and none is ever given it from memory."""
    choices = [str(o) for o in field.get("options") or [] if o]
    return bool(field.get("heading")) and (field.get("named_by") == "choices" or len(choices) > 1 and norm(
        clean_label(field.get("label") or "")) == norm(clean_label(" / ".join(choices))))


def past_places(fields: Iterable[dict], prof: Profile) -> set[str]:
    """The employers and schools a page's jobs and schools show that the profile doesn't have (a site's own reading of
    the resume, or the person's typing), and the addresses, dates, supervisors and pay in the rows of those: their
    past, which no scrubber knows from the profile."""
    known = {norm(e.get(name)) for key, name in (("work_history", "company"), ("education_history", "school"))
             for e in profile_entries(prof, key)}
    shown = set()
    for f in fields:
        value = f.get("value")
        if not one_entrys(f) or not isinstance(value, str) or is_empty_value(value) or unset_choice(f):
            continue
        label = norm(clean_label(f.get("label") or ""))
        attrs = {next((a for pattern, a in rules if re.search(pattern, label)), None)
                 for rules in (_WORK_FIELDS, _EDUCATION_FIELDS)}
        if attrs & {"company", "school"} and norm(value) not in known \
                or f.get("whose") and f.get("kind") == "text" and attrs & {"skip", "start", "end", "location"}:
            shown.add(value.strip())
    return shown


def entry_of(field: dict, prof: Profile) -> tuple[str, str] | None:
    """For a box in a job's or school's block that the profile is where its answer lives (a job's
    title or dates, a school's degree): that entry in words ("Safety Technician at Example Fab")
    and which list it's from ("work", "education"; "extra" for a block past the profile's
    entries). None for any other box, a block's "Reason for leaving" or "Day" among them."""
    slot = _entry_slot(field, prof)
    if slot is None or slot[3] in (None, "skip") or slot[1] == 0 and field.get("phenom"):
        return None
    key, n, entries, attr = slot
    if attr in ("start", "end") and norm(field.get("sublabel")) == "day":
        return None
    if n == 0 and field.get("school_shown"):
        return str(field["school_shown"]), "education"  # (no number: a school of theirs in words the profile hasn't)
    if not 0 < n <= len(entries):
        thing = "job" if key == "work_history" else "school"
        return f"{field.get('section')} (your profile has no {thing} {n})", "extra"
    if key == "work_history":
        return _entry_name(entries[n - 1]), "work"
    return str(entries[n - 1].get("school") or "").strip() or str(field.get("section")), "education"


def entry_named(field: dict, prof: Profile) -> bool:
    """Does a list or search box in a job's or school's block ask for its employer or school, which the profile gives?
    Left empty, it's the site's list that doesn't have it (Five Guys' list of schools has colleges alone, and dropped
    the high school typed in it, live, Dec 26), never something the profile lacks."""
    slot = _entry_slot(field, prof) if field.get("kind") in ("combobox", "listbox", "select") else None
    if slot is None or slot[3] not in ("school", "company") or not 0 < slot[1] <= len(slot[2]):
        return False
    return not is_empty_value(slot[2][slot[1] - 1].get(slot[3]))


def month_missing(field: dict, prof: Profile) -> bool:
    """Is this a date box of a job's or school's block that takes no date without its month (a browser's own date or
    month box), where the profile gives only the year?"""
    slot = _entry_slot(field, prof) if field.get("input_type") in ("month", "date") else None
    if slot is None or slot[3] not in ("start", "end") or not 0 < slot[1] <= len(slot[2]):
        return False
    month, year = parse_month_year(entry_dates(slot[2][slot[1] - 1])[slot[3] == "end"])
    return bool(year and not month)


# How a school attended without finishing a degree is written in the profile (setup writes it so)
NO_DEGREE = "Some college (no degree)"


def no_choice_for_no_degree(field: dict, prof: Profile) -> bool:
    """A school's Degree list with nothing for the entry's classes without a degree (a Workday
    site's lists only High School, GED, Associates and up, live, Oct 2026): writing "Some college
    (no degree)" in the profile can't place it there, and none of the others is ever picked for
    it (coursework is not a degree). The pick there is the person's."""
    slot = _entry_slot(field, prof)
    if slot is None or slot[0] != "education_history" or slot[3] != "degree" or not field.get("options") \
            or list_unloaded(field):  # (a list with nothing at all has nothing for anything: not loaded)
        return False
    _, n, entries, _ = slot
    if not 0 < n <= len(entries) or finished_degree(entries[n - 1].get("degree")):
        return False
    said = str(entries[n - 1].get("degree") or "").strip()  # ("Not completed", say)
    return all(choose_option(words, field["options"]) is None for words in {said, NO_DEGREE} if words)


# A school's degree that says no degree was finished there: classes taken, not a degree missing from the profile (an
# empty one), nor one under way ("BS in progress", "expected 2027")
_CLASSES_ONLY = re.compile(r"\bno degree\b|\bsome college\b|\bcourse ?work\b|\bclasses\b|\bnot (?:completed|"
                           r"finished)\b|\bdid(?: not|n't) (?:finish|complete)\b|\bnon-?degree\b|\battended\b", re.I)


def classes_only(field: dict, prof: Profile) -> bool:
    """A box in a school's block whose profile entry says no degree was finished there ("Some college (no degree)")."""
    slot = _entry_slot(field, prof)
    if slot is None or slot[0] != "education_history":
        return False
    _, n, entries, _ = slot
    return 0 < n <= len(entries) and bool(_CLASSES_ONLY.search(str(entries[n - 1].get("degree") or "")))


def list_unloaded(field: dict) -> bool:
    """A list read with its placeholder alone ("Select One") and no choice at all: one the page didn't finish loading
    (Grand Canyon University's Workday Degree list, run 61; in runs 57 to 60 it had its degrees). Not a search prompt,
    whose choices come as it's typed in."""
    options = field.get("options") or []
    return field.get("kind") in ("select", "listbox", "combobox") and not field.get("search") and bool(options) \
        and all(is_empty_value(o) for o in options)


def entry_list_unloaded(field: dict, prof: Profile) -> bool:
    """A school's Degree or major list read with its placeholder alone (list_unloaded), in a block the profile has
    that answer for. Only those: a list that fills once another box is chosen (a State after its Country) shows its
    placeholder alone until then, and a block past the profile's entries, or an answer the profile lacks, is said for
    what it is."""
    slot = _entry_slot(field, prof)
    if slot is None or slot[0] != "education_history" or slot[3] not in ("degree", "major") or not list_unloaded(field):
        return False
    _, n, entries, attr = slot
    return 0 < n <= len(entries) and bool(str(entries[n - 1].get(attr) or "").strip())


# A list's own choice for a school it doesn't name
_UNLISTED_SCHOOL = {"other", "not listed", "school not listed", "other school", "other not listed", "not on the list",
                    "my school is not listed"}
_A_COLLEGE = re.compile(r"\b(?:college|university|institute|academy|seminary)\b", re.I)


def school_not_listed(field: dict, prof: Profile) -> str | None:
    """What to say of a school's list that doesn't name the profile's school (Five Guys' "School Name"):
    the list's own "Other" or "Not listed" where it has one (never a near name), else, for a high school, that the list
    is of colleges. None for any other box, a school the list does name, and a list that says neither."""
    slot = _entry_slot(field, prof)
    if slot is None or slot[0] != "education_history" or slot[3] != "school":
        return None
    _, n, entries, _ = slot
    options = [str(o) for o in field.get("options") or [] if not is_empty_value(o)]
    school = str(entries[n - 1].get("school") or "").strip() if 0 < n <= len(entries) else ""
    if not school or not options or choose_option(school, options, names=True) is not None:
        return None
    other = next((o for o in options if norm(o) in _UNLISTED_SCHOOL), None)
    if other is not None:
        return f"its list has \u201c{other}\u201d for a school it doesn't name: choose that, never a near name"
    if re.search(r"\bhigh school\b", school, re.I) and all(_A_COLLEGE.search(o) for o in options):
        return "its list is of colleges and universities alone"
    return None


def degree_not_listed(field: dict, prof: Profile) -> str | None:
    """The profile's degree for a school whose Degree list has no choice for it (a Workday site's list was
    Certificate, Foundation, Associate, Bachelor ... Some College, No degree, with no high school or GED:
    live test 2, issue #112, note 16), which isn't the profile missing it. That degree, else None."""
    slot = _entry_slot(field, prof)
    if slot is None or slot[0] != "education_history" or slot[3] != "degree" or not field.get("options") \
            or list_unloaded(field):  # (nothing at all: not loaded, not without the profile's degree)
        return None
    _, n, entries, _ = slot
    if not 0 < n <= len(entries):
        return None
    said = str(entries[n - 1].get("degree") or "").strip()
    if not said or no_choice_for_no_degree(field, prof):
        return None
    return said if choose_option(said, field["options"], major=str(entries[n - 1].get("major") or "")) is None else None


def degree_kinds_listed(field: dict, degree: str) -> list[str]:
    """A Degree list's choices of the profile's degree level, when it has several kinds of it and the
    profile's degree names none ("Bachelor of Arts", "Bachelor of Science" for "Bachelor's Degree":
    Onto's Workday, nightly live check Oct 11). Empty otherwise."""
    level = degree_key(degree)
    if not level or degree_kind(degree):
        return []
    same = [o for o in field.get("options") or [] if isinstance(o, str) and degree_key(o) == level]
    return same if len({degree_kind(o) for o in same} - {None}) > 1 else []


def _resolve_entry(field: dict, prof: Profile) -> tuple[bool, Answer | None]:
    """(handled, answer) for fields inside a numbered block like "Work Experience 2"."""
    slot = _entry_slot(field, prof)
    if slot is None:
        return False, None
    key, n, entries, attr = slot
    if not 0 < n <= len(entries):
        return True, None
    entry = entries[n - 1]
    if attr is None:
        return True, None  # e.g. "Hours per week": not something the profile holds
    rule = f"{key}[{n}].{attr}"
    dates = dict(zip(("start", "end"), entry_dates(entry)))
    current = is_present(dates["end"]) or entry.get("current") is True
    if attr == "skip":
        return True, None  # e.g. "Employer Phone": not something the profile holds
    if attr == "current":
        return True, Answer(current, rule)
    if (attr == "end" and key == "education_history" and "graduat" in norm(clean_label(field.get("label") or ""))
            and not finished_degree(entry.get("degree"))):
        return True, None  # a school not finished: no graduation date to give
    if attr == "end" and current:
        return True, Answer(SKIP, rule)
    if attr in ("start", "end"):
        value = _date_value(field, dates[attr])
        return True, (Answer(value, rule) if value else None)
    value = entry.get(attr)
    return True, (Answer(str(value).strip(), rule) if value not in (None, "") else None)


# A note from the employer inside a question ("Note: this position is not eligible for visa
# sponsorship.", "(We are unable to sponsor visas for this role.)"): not part of what's asked
_EMPLOYER_NOTE = re.compile(
    r"\b(we|this (position|role|job|opportunity)|the (company|employer|position|role))\b.{0,60}"
    r"\b(not|unable|cannot|can t|can't|won t|won't|no)\b.{0,40}sponsor|not eligible for .{0,30}sponsor|"
    r"unable to sponsor|\bno (visa |employment )?sponsorship (is )?(available|offered|provided)", re.I)
# Work questions about other countries: the profile's work facts are about the United States
_OTHER_COUNTRIES = re.compile(
    r"\b(canada|mexico|united kingdom|uk|england|britain|ireland|germany|netherlands|france|belgium|italy|spain|"
    r"switzerland|austria|sweden|denmark|norway|finland|poland|czech|israel|india|china|japan|korea|taiwan|singapore|"
    r"malaysia|philippines|vietnam|thailand|australia|new zealand|brazil|costa rica|european union|eu)\b")
_WORK_RULES = {"no_sponsorship", "sponsorship", "authorized", "work_proof", "us_person", "us_citizen", "citizenship",
               "visa_holder", "citizenship_proof", "citizen_or_authorized"}
_OTHER_THAN = re.compile(r"\b(other than|another country|any (other )?country|foreign)\b")
# Documents other than a resume that a lone file box may ask for
# a file list's boxes (Taleo's): the file chosen for this application, and the one that's the resume
# (its row says which)
_FILE_PICKED = re.compile(r"^\s*select the file:\s*(.+?)\s*$", re.I)
_FILE_IS_RESUME = re.compile(r"^\s*(?:this )?document is (?:a|the|your) (?:resume|cv)\s*$", re.I)
_OTHER_DOCUMENT = re.compile(r"\b(degree|diploma|transcripts?|certificat\w*|licen[cs]e|"
                             r"passport|portfolio|writing sample|"
                             r"work sample|recommendation|references?|identification|photo\w*|dd ?214)\b")
# The documents beyond a resume and a cover letter that a file box may ask for, each the profile's documents.<slot>
# (config.EXTRA_DOCUMENTS), and the kinds of each a box may name: the words naming the kind (normalised: "transcript(s)"
# reads "transcript s"), and the words of a file's name that say a file is one. Unofficial transcripts; a reference list
# ("Reference Contact Information": NSHE's Workday, run 144); certificates, which hold three kinds: diplomas (a degree's
# too), licenses and certificates proper, told apart by their files' names (_extra_document)
_SLOT_KINDS: dict[str, list[tuple[re.Pattern[str], re.Pattern[str]]]] = {
    "transcripts": [(re.compile(r"\btranscripts?\b"), re.compile(r""))],
    "references": [(re.compile(r"\breferences?\b"), re.compile(r""))],
    # (a degree, a GED, a high school equivalency: a diploma's kind; "certificate" beside one is that diploma's noun,
    # "GED certificate", "Certificate of Degree": _certificate_kinds)
    # (a file's name says a kind only in whole words, digits beside them or not: GED_2015.pdf, diploma2019.pdf,
    # CPR_cert.pdf; never "ged" in managed-services or Acknowledged, "diploma" in diplomat, "cert" in Concert)
    "certificates": [(re.compile(r"\b(diplomas?|degrees?|ged|equivalency)\b"),
                      re.compile(r"(?<![a-z])(diplomas?|degrees?|ged)(?![a-z])")),
                     (re.compile(r"\b(licen[cs]es?|licensure)\b"),
                      re.compile(r"(?<![a-z])(licen[cs]es?|licen[cs]ed|licensure)(?![a-z])")),
                     (re.compile(r"\bcertificat\w*"),
                      re.compile(r"(?<![a-z])(certs?|certificates?|certifications?|certified)(?![a-z])"))],
}
_SLOT_WORDS = {slot: re.compile("|".join(words.pattern for words, _ in kinds)) for slot, kinds in _SLOT_KINDS.items()}
# ...and the words of a box that asks for something else beside them or instead, which never gets one of them:
#   - a resume or a cover letter, a writing or work sample, a portfolio;
#   - a letter someone else wrote: a letter of reference or recommendation ("Letter(s) of Reference", "Letters from your
#     references"), never the person's list of references;
#   - a form to sign or fill, named so beside the document's word: a reference release, waiver, authorization,
#     consent, questionnaire, request, verification, form or check form, a transcript request, release or
#     authorization ("Reference Release Form", "Reference Forms", "Transcript request form", "Request transcripts"),
#     an authorization or consent to contact references or release transcripts, a waiver of, anything to sign with a
#     release, a waiver, an authorization, a consent or a form ("References: please sign the attached release"); never
#     a box that only says these words elsewhere ("Reference checks will be conducted", "you consent to us contacting
#     your references", "transcripts with the application form"), but for "Reference Checks" as the box's whole subject;
#   - a job's own reference, or a number: its requisition or posting's ("Job Reference: R12345", "Reference Code 4421"),
#     a license's or a certificate's number ("Professional License Number"; never "include license numbers");
#   - a military transcript or training record (a JST, AARTS, CCAF or SMART transcript: never the college transcript
#     the profile holds; "Military transcripts (JST) or college transcripts" is the person's);
#   - proof of eligibility, status or identity: service (a DD-214, a discharge, a veteran's preference), tribal
#     enrollment or Indian blood (a CIB or CDIB, an Indian or Native American preference), a driver's license or CDL,
#     an ID (never "ID number must be visible"), a passport, a photo, a Social Security card, an I-9's, a visa, a work
#     permit, wherever said; and citizenship, naturalization, Schedule A, a disability, health, a vaccination or an
#     immunization (TB), a physical, a drug screen, a medical or insurance certificate, a marriage, birth or death
#     certificate, fingerprints, a background check, police or good conduct, good standing, a clearance or eligibility
#     as what a certificate, a card, a letter or a proof is of ("Certificate of Citizenship", "Certificate of
#     Vaccination", "Certificate of Good Standing", "Disability certification", "proof of eligibility")
_PROOF_OF = (r"(citizenship|naturali[sz]ation|schedule a|disability|medical|health|vaccinations?|vaccines?|"
             r"immuniz\w*|(tb|tuberculosis)( skin)?( test| screening)?|physical( exam\w*)?|drug( test| screen)?|"
             r"insurance|marriage|birth|death|"
             r"fingerprint( clearance)?|clearance|good standing|good conduct|conduct|police( clearance)?|"
             r"background( check)?|eligibility|employment eligibility|immigration|residency)")
_PROOF = r"(certificates?|certifications?|cards?|letters?|proof|verifications?|documentation|evidence)"
_FORM = r"(releases?|waivers?|authorizations?|authorize|consents?|questionnaires?|requests?|forms?|verifications?)"
_NOT_A_SLOT = re.compile(r"\b(resume|cv|curriculum|cover|writing samples?|work samples?|portfolios?|"
                         r"recommendations?|letters?( s)? (of|from)|reference letters?|"
                         r"references? " + _FORM + r"|references? checks? (forms?|consents?|authorizations?)|"
                         r"references? checks?$|" + _FORM + r" (form )?(for |of )?references?|"
                         r"transcripts? (requests?|releases?|authoriz\w*)|requests? (for )?(official |unofficial |"
                         r"your )?transcripts?|release (of )?(your )?(references?|transcripts?)|"
                         r"(authoriz\w*|consents?|permission) (to|for) (contact|release|obtain|check|verify|request)|"
                         r"waivers? of|verification forms?|sign(ed|ature|ing)?\b.*\b(releases?|waivers?|authoriz\w*|"
                         r"consents?|forms?)|(releases?|waivers?|authoriz\w*|consents?|forms?)\b.*\bsign(ed|ature)?|"
                         r"(licen[cs]e|licensure|certificate|certification|employment) verifications?|"
                         r"(job|vacancy|requisition|req|posting|position) references?|"
                         r"references? (number|no|code|id)|(licen[cs]e|certificate|certification) (number|no)|"
                         r"dd ?214|discharge|veterans?|military|jst|joint services|aarts|ccaf|smart transcripts?|"
                         r"indian|tribal|cib|cdib|native american|cdl|drivers?|driver s|"
                         r"driving|identification|id(?! numbers?\b)|passport|photo\w*|social security|i ?9|visas?|"
                         r"work permits?|green card|"
                         + _PROOF_OF + r" " + _PROOF + r"|" + _PROOF + r" of " + _PROOF_OF + r")\b")
# A section that is about the person's references as people: the one place a section alone (a box named "Attach" in
# it) picks the reference list. Never a "Reference Information" or "Job Reference" heading, which may be the job's
_REFERENCES_SECTION = re.compile(r"^((professional|personal|work|character|employment) )?references?"
                                 r"( (list|contacts?|contact information))?$|\blist of (your )?references\b|"
                                 r"\b(professional|personal|work|character|employment) references\b|"
                                 r"\breferences? contact information\b")
# Words that name a document the profile holds (a box whose label has them is named by its label alone: _file_words)
_NAMES_DOCUMENT = re.compile(r"resume|\bcv\b|curriculum|cover|" + "|".join(p.pattern for p in _SLOT_WORDS.values()))
# The words of a certificate box that say nothing of which certificate it is: what's left names one ("Food Handler
# Certificate", "Nursing license", "Equipment certifications (e.g., forklift)"), which only a file whose name says so
# goes into (_extra_document)
_ANY_CERTIFICATE = {
    "please", "upload", "uploads", "attach", "attached", "attachment", "attachments", "copy", "copies", "scan",
    "scanned", "image", "file", "files", "document", "documents", "documentation", "proof", "of", "your", "my", "a",
    "an", "the", "any", "all", "or", "and", "if", "available", "applicable", "here", "required", "require", "requires",
    "for", "this", "position", "job", "role", "professional", "current", "currently", "valid", "active", "official",
    "unofficial", "relevant", "include", "including", "includes", "other", "additional", "supporting", "with", "in",
    "to", "from", "as", "be", "must", "may", "optional", "front", "back", "both", "sides", "side", "latest", "most",
    "recent", "held", "hold", "have", "has", "you", "issued", "state", "high", "school", "eg", "e", "g", "etc", "such",
    "list", "below", "above", "one", "more", "related", "completed", "completion", "training", "earned", "obtained",
    "provide", "submit", "possess", "need", "needed", "s", "verification", "pdf", "doc", "docx", "jpg", "png", "max",
    "mb", "kb", "size", "format", "formats", "accepted", "select", "drop", "drag", "browse", "choose", "that",
    "are", "is", "we", "us", "on", "at", "by", "these", "those", "each", "every", "per", "up", "it", "them", "their",
    "certified", "true", "legible", "clear", "attaching", "uploading", "where",
    # (and the words that say what sort of certificates, never which one: "Industry certifications", "Equipment
    # certifications (e.g., forklift)")
    "industry", "equipment", "technical", "trade", "trades", "national", "recognized", "accredited", "specialized",
    "special", "listed", "work",
    # (and what a certificate of something general is of: "Certificate of Completion", "…of Achievement")
    "achievement", "attendance", "participation", "recognition", "excellence", "merit", "appreciation",
    "accomplishment", "course", "courses", "program", "programs",
    # (and what a degree is, said in general: "Highest degree earned", "College degree")
    "highest", "college", "university", "academic", "postsecondary", "secondary", "final",
}


def _file_words(label: str, section: str) -> str:
    """A file box's own words (both normalised): its label where that names a document the profile holds
    ("Transcripts" in a section "Cover Letter and Other Documents" is a transcript's box, "Resume" in a section
    "Cover letter and resume" a resume's), else its label and its section ("Attach" under "Transcripts")."""
    return label if _NAMES_DOCUMENT.search(label) else f"{label} {section}".strip()


def _box_words(field: dict) -> tuple[str, str, str]:
    """A file box's words as documents_asked reads them: its label and its section (each normalised), and its own
    words (_file_words)."""
    label = norm(clean_label(_without_notes(field.get("label") or field.get("name") or "")))
    section = norm(field.get("section"))
    return label, section, _file_words(label, section)


def documents_asked(field: dict) -> list[str]:
    """The documents of config.EXTRA_DOCUMENTS (transcripts, references, certificates) a file box asks for, by its own
    words (_file_words), in the order it names them: Las Vegas Valley Water District's "...a copy of your
    transcript(s), diploma(s), and/or certificate(s) here" asks for transcripts, then certificates. Empty where it
    names none of them, or names something else too (_NOT_A_SLOT: a resume, a letter of reference, a form to sign, a
    job's reference number, a proof of eligibility or identity), which is never given one of these. A reference list
    only by the box's own label, or by a section about references as people (_REFERENCES_SECTION)."""
    if field.get("kind", "file") != "file":
        return []
    label, section, words = _box_words(field)
    if _NOT_A_SLOT.search(words):
        return []
    found = sorted((m.start(), slot) for slot, pattern in _SLOT_WORDS.items() if (m := pattern.search(words)))
    return [slot for _, slot in found
            if slot != "references" or _SLOT_WORDS["references"].search(label) or _REFERENCES_SECTION.search(section)]


def documents_named(field: dict) -> list[str]:
    """The documents of config.EXTRA_DOCUMENTS a file box's words (its label and its section) name at all, whether it
    asks for one or not (documents_asked: "Reference Release Form" names the reference list, and asks for a form)."""
    label, section, _ = _box_words(field)
    return [slot for slot, words in _SLOT_WORDS.items() if words.search(f"{label} {section}")]


def references_page_current(prof: Profile, path: str | Path) -> bool:
    """Is this the page the desk made of the profile's references: entries as they are now (its Markdown, kept beside
    it, the same as render.references_markdown makes of them)? Never with no entries: one made before they were taken
    out, or changed since (a render that then failed), is no longer theirs to send."""
    from .render import references_markdown  # (render drives a browser: imported when asked)

    markdown = references_markdown(prof)
    if not markdown:
        return False
    try:
        return Path(path).with_suffix(".md").read_text(encoding="utf-8") == markdown
    except (OSError, UnicodeDecodeError):
        return False


def document_files(prof: Profile, job: dict | None, slot: str) -> list[str]:
    """The files for one of config.EXTRA_DOCUMENTS: the profile's own (documents.<slot>, the ones there); for a
    reference list with none, the page the desk made for this job from the profile's references: entries (its folder's
    <Name>_References.pdf: server's references_page), only while it's made of them as they are now."""
    files = [str(p) for p in prof.document_files(slot)]
    if not files and slot == "references":
        made = tailored_document(job or {}, "references")
        files = [made] if made and references_page_current(prof, made) else []
    return files


# A date box asking when something else happened, not the date a form is signed
_OTHER_EVENT = re.compile(r"\b(conviction|criminal|offen[cs]e|incident|violation|accident|military|service|discharge|"
                          r"availability|available|employment|education|experience|history|"
                          r"birth|licen[cs]e|certif\w*)\b")
# A signing date label's words about something else signed, or another day ("Date signed (if you signed a non-compete
# with your current employer)", "...the attached offer letter", "...the date you were last employed": the review of
# Oct 18)
_OTHER_SIGNING = re.compile(r"\b(non ?compete|offer letter|agreements?|employed)\b")
# A signature box that is the signing date's ("Employment Application Signature Date", "Date of Signature") or the
# signature's and the date's in one ("Signature and Date"), as the normalized label says; or one whose entry verb takes
# the date ("Enter the date beside your electronic signature"), as written: never the name. One that only mentions a
# date keeps it ("type your full name, the date is recorded automatically", "enter your full name, not the date")
_SIGNING_DATE_NAMED = re.compile(r"\b(signature (and )?dates?|date signed|date of signature)\b")
_DATE_TO_ENTER = re.compile(r"\b(enter|type|write|provide|fill in|put)\s+(in\s+)?(the\s+|a\s+)?(today[’']?s\s+|"
                            r"current\s+)?dates?\b", re.I)
# A sponsorship question about another person's need ("...required for your spouse or dependents?", "...for any family
# member?"), or about the employer's policy with no need of the person's in it ("Is sponsorship available for
# candidates who need it?", "Does Acme offer sponsorship?"): not the person's own. "Will you require the company to
# provide sponsorship?" is theirs
_THEIR_FAMILY_SPONSORSHIP = re.compile(r"\bfor (any of )?(your |his |her |their |a |any )?(domestic )?(spouse|"
                                       r"partner(?! (compan|organi|firm|"
                                       r"site|location|agenc|employer|facilit))|husband|wife|dependents?|child(ren)?|"
                                       r"family( members?)?|relatives?)\b")
_EMPLOYER_SPONSORSHIP = re.compile(r"\bsponsor\w* (is |be )?(available|offered|provided)\b|"
                                   r"\b(offer|provide)s? (any )?(visa |employment |immigration )?sponsor")
_YOUR_NEED = re.compile(r"\byou\b.{0,40}\b(require|need)|\b(require|need)\w*\b.{0,60}\bfor you\b")


# Five Below's note after its age questions, whole: who is a minor and the paperwork they bring, nothing asked
_AGE_NOTE = re.compile(
    r"(?<=\?)\s*note:\s*[\w' ]{1,40} requires you to be at least 16 years old to work at any of our locations\.\s*"
    r"applicants between the ages of 16\s*-\s*18 are considered minors and must provide (?:state )?required paperwork "
    r"to work at [\w' ]{1,40}\.?\s*\*?\s*$", re.I)


def _without_notes(label: str) -> str:
    """The question without the employer's notes in it, which say what the employer offers, or
    an aside ("Do you currently reside in the United States? (Please note, your answer ...)")."""
    label = re.sub(r"(?<=\?)\s*\(\s*(please )?note\b[^)]*\)?", " ", label or "", flags=re.I).strip() or label
    parts = re.split(r"(?<=[.?!])\s+|[()]", label or "")
    kept = [p for p in parts if p.strip() and not _EMPLOYER_NOTE.search(p)]
    return " ".join(kept) if len(kept) < len([p for p in parts if p.strip()]) else label


_METRO_SECTION = re.compile(r"\b(metropolitan|metro area|(closest|nearest) (major )?city)\b")
_METRO_PART = re.compile(r"region|area|city|metro(politan)?( area| city)?")
# A list whose own label says no more than that it's a choice ("Type", "Select one"), under words that ask how the
# person heard of the job ("Source Tracking", "How did you hear about us?": never a bare "Source", nor "Source of
# funds", the review of fix-notice-source): that question's
_BARE_CHOICE = re.compile(r"type|(please )?(select|choose)( one)?")
_HEARD_SECTION = re.compile(r"(how|where) did you (first )?(hear|find|learn (about|of|that))|"
                            r"\bhow you (first )?(heard|found out|learned|learnt) (about|of)\b|"
                            r"^source (tracking|of (application|referral))\b")
# A source's own words that name a referral ("Referral Source", "Source of Referral"), which make it no one else's
_SOURCE_REFERRAL = re.compile(r"\breferral source\b|\bsource of referral\b")


def _someone_elses_source(label: str, section: str) -> bool:
    """Is a source by its name ("Referral Source", or a bare "Type" under the words that ask) about someone else, a
    referrer's or a recruiter's details, by its section ("Employee Referral") or its own words beyond a source's?"""
    return bool(_SOMEONE_ELSE.search(_SOURCE_REFERRAL.sub(" ", f"{label} | {section}"))
                or _ROLE_SECTION.search(section))


# A section that asks for a referrer's or a recruiter's details ("Referrer Name and Email", "Recruiter Contact"), and a
# box's words that ask for a person ("If referred, please list the employee's name"; never an email, a way people hear
# of a job too): never "Referral Information", "Source / Referral" or "Referrals", whose how-heard question is the
# person's (the reviews of fix-notice-source)
_REFERRER_DETAILS = re.compile(r"\b(referr\w*|recruit\w*)\b.{0,30}\b(names?|e ?mail|phone|contact|details)\b|"
                               r"\b(names?|e ?mail|phone|contact|details)\b.{0,30}\b(referr\w*|recruit\w*)\b")
_ASKS_A_PERSON = re.compile(r"\b(names?|who|whom)\b")


def _not_how_heard_here(listed: bool, label: str, kind: str, section: str) -> bool:
    """Is a box whose words ask how the person heard of the job (`listed`: by a source's name, HOW_HEARD_LIST) about
    someone else instead? A source by its name, where its label or section names someone else (_someone_elses_source);
    the question in so many words (HOW_HEARD) only where its section asks for a referrer's or a recruiter's details, or
    it's a box to type in that asks for a person too. A list's "How did you hear about this position? If referred by an
    employee, please include their name." is still how the person heard, as before."""
    if listed:
        return _someone_elses_source(label, section)
    return bool(_REFERRER_DETAILS.search(section) or _ROLE_SECTION.search(section)
                or kind in ("text", "textarea") and _ASKS_A_PERSON.search(label))


# A box that declines to answer the question it names ("I decline to say Gender")
_DECLINE_BOX = re.compile(r"^\s*i (?:decline|prefer not|do not wish|don'?t wish) to (?:say|answer|disclose|state|"
                          r"self-identify|identify)\b[\s:,-]*(\S.{1,150}?)\s*$", re.I)


# A question that asks the person to agree to something, or whether something may be done with them or their details
_ASKS_CONSENT = re.compile(r"\b(consents?|consenting|agree|agreeing|authori[sz]e|permit|permission|allow|opt(ing)? in|"
                           r"(may|can) (we|our)|acknowledge|accept|sign (me )?up|"
                           r"(like|want|wish|interested) (to|in) (receiv\w*|join\w*|hear\w*|be contacted))\b", re.I)


def _yes_to_what_the_desk_never_agrees_to(label: str, ans: Answer) -> bool:
    """Is this a rule's own Yes, from a word the question happens to have ("travel", "relocation"), to a consent the
    desk never gives (never.py: their details shared, texts, marketing, a waiver)? What the person answered themselves
    is theirs."""
    return not ans.rule.startswith("answers[") and polarity(str(ans.value)) is True \
        and bool(_ASKS_CONSENT.search(label)) and bool(_never_for_them(label))


def listed_names(prof: Profile, *keys: str) -> list[str]:
    """The names under these keys of the profile (`skills`, `certifications`): a list, each entry a name or a mapping
    with a `name`, or one line of names with commas."""
    names: list[str] = []
    for key in keys:
        value = prof.get(key)
        for item in value.split(",") if isinstance(value, str) else value if isinstance(value, list) else []:
            name = item.get("name") if isinstance(item, dict) else item
            if isinstance(name, str) and norm(name):
                names.append(name)
    return names


def _skill_type(field: dict, prof: Profile, skill: str) -> Answer | None:
    """The "Type" of one row of a skills and certifications table (formjs's `skill_row`): a certification of the
    profile's, named word for word, is one. A skill's level is the person's to say, for this application alone: never
    guessed, which could overstate it, and never an answer remembered for another box called "Type"."""
    if norm(skill) not in {norm(n) for n in listed_names(prof, "certifications")}:
        return None
    choice = next((o for o in field.get("options") or [] if re.match(r"certification\b", norm(o))), None)
    return Answer(choice, "certifications") if choice else None


def resolve_field(field: dict, prof: Profile, job: dict | None = None, file_inputs_on_page: int = 1,
                  unmatched: list[Answer] | None = None) -> Answer | None:
    """The answer for a field, or None. A self-identification answer the profile gives but the
    field's choices don't have is added to `unmatched`, so it can be said rather than skipped.
    The common questions' answers (the question bank's, in answers.yaml) come last: only where nothing
    else answers, and never in a block about a past job or a school."""
    if field.get("whose"):
        return None  # (a row showing a job or school the profile doesn't have: left as it is)
    if skill := field.get("skill_row"):
        return _skill_type(field, prof, str(skill))
    if field.get("heading"):
        return _renamed_ticks(field, prof, job, unmatched)
    if (title := norm((job or {}).get("title"))) and norm(field.get("section")) == title \
            or _JOBS_NUMBER.search(str(field.get("section") or "")):
        # (the job's title or number over its form names no one: "Emergency Room Nurse", "Job Reference: JR-20431")
        field = {**field, "section": ""}
    ans = _dated(field, _resolve_field(field, prof, job, file_inputs_on_page, unmatched))
    kind = field.get("kind", "text")
    label = field.get("label") or field.get("name") or ""
    if ans is not None and _yes_to_what_the_desk_never_agrees_to(f"{label} {field.get('around') or ''}", ans):
        return None
    # (never a box asking for an explanation: "If you were ever terminated from a job, please explain" is no place for
    # the common question's "No"; a list's "If yes, please explain" is only its hint, and its choice is answered. Nor a
    # question a rule leaves to the person on purpose: a past job's pay, a move under way: the review of 0.3.187)
    if ans is None and kind not in ("checkbox", "file", "password") \
            and not _PAST_BLOCK.search(norm(field.get("section"))) and not anothers_section(field.get("section")) \
            and not (kind in ("text", "textarea") and _EXPLAIN.search(norm(label))) \
            and ((pay := _takes_kept_pay(field, label)) or not _left_on_purpose(label)) \
            and not _not_theirs_to_say("", re.sub(r"\bthat you .*", " ", norm(label))):
        # (nor under another person's section: a reference's "Best time to call" isn't the person's own, the review of
        # 0.4.55; nor a question about someone else, or turned round)
        # (a star before and a colon after, SCREEN's "* Are you able to lift up to 35 pounds?:", are marks, not words)
        common = re.sub(r"^\s*\*\s+|\s*:\s*\*?\s*$", "", _without_notes(label))
        ans = _kept_pay(prof, field, pay) if pay else _dated(
            field, _own_line(prof, common) or _answer_bank(prof, common, job, common=True, field=field)
            or _implied_answer(prof, common, re.sub(r"^\s*\*\s+|\s*:\s*\*?\s*$", "", label)))
        if ans is not None:
            ans = _by_its_entry(prof, field, label, ans)
        if ans is not None and not pay and _left_on_purpose(label, _HOURLY_ONLY):
            ans = _by_the_hour(ans, field)
        if ans is not None and _plain_entry(ans.rule):
            # (a `plain` common question's: never where a note was read out of the label, and in a list only the
            # choice that is the answer itself)
            ans = _only_exact(field, ans) if norm(_without_notes(label)) == norm(label) else None
        if ans is not None and kind == "textarea" and polarity(str(ans.value)) is not None:
            ans = None  # (a bare yes or no in a text area: a free answer, "Two weeks after an offer", goes in)
        if ans is not None and kind in _SOURCE_LISTS and field.get("options") and is_how_heard(ans.rule, label):
            # (the common question's general answer, in this list's words, as the profile's is)
            ans = _choose_from_options(field, prof, job or {}, ans, kind, norm(clean_label(label)),
                                       norm(field.get("section")), unmatched)
    if ans is not None and ans.rule.startswith("answers[") and asks_citizenship_status(label):
        # (a citizenship status remembered before is another list's: a status in the country applied in there, maybe
        # another country's or a group's entry. Asked: Desk.answer keeps it for its application alone)
        return None
    if ans is not None and ans.rule.startswith("answers[") and ans.value != SKIP:
        # (nor the choice a kept answer came to, where the choice itself agrees to what the desk never agrees to: a kept
        # "Yes" to a question whose one choice is "Yes, send me text messages". _answer_bank read only the "Yes")
        from .review_check import agrees_to  # (review_check reads this module)
        if agrees_to(field, ans.value):
            return None
    if ans is not None and kind == "checkbox_group" and _says_any_shift(ans.value, field):
        every = _every_shift(field, prof)
        return Answer(every, ans.rule) if every else None
    return ans


_ANY_SHIFT = re.compile(r"(?:i (?:can|will) work )?(?:any|all)(?: of the)? shifts?|open to (?:any|all) shifts?")
_SHIFT_CHOICE = re.compile(r"(?:(?:early|late|mid) )?(?:(?:morning|day|afternoon|evening|night|overnight|weekend|swing|"
                           r"graveyard|1st|2nd|3rd|first|second|third)s?)(?: shifts?)?")


def _says_any_shift(value: Any, field: dict) -> bool:
    """An answer of any or all shifts, to a list of shifts that has no such choice of its own."""
    return isinstance(value, str) and bool(_ANY_SHIFT.fullmatch(norm(value))) \
        and bool(re.search(r"\bshifts?\b", norm(field.get("label") or ""))) \
        and not any(said_alike(o, value) for o in field.get("options") or [])


# What a shift's brackets may say: its hours or days, nothing else ("Day (7am - 3pm)", "Weekend (Sat & Sun)")
_HOURS_OR_DAYS = re.compile(r"(?:\d{1,2}(?::\d\d)?|[ap]\.?m\.?|noon|midnight|hours?|hrs?|to|and|through|thru|"
                            r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:days?)?|[\s&,/\u2013\u2014-])*",
                            re.I)


_WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_A_DAY = r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*"


def _shift_days(option: str) -> set[int]:
    """The days a shift's brackets name (0 is Monday), a range's ("Sunday - Thursday") with all it covers."""
    days: set[int] = set()
    for said in re.findall(r"[(\[]([^)\]]*)[)\]]", option.lower()):
        said = re.sub(r"\d{1,2}(?::\d\d)?(?:\s*[ap]\.?m\.?)?|\b(?:noon|midnight)\b", " ", said)  # (hours aside)
        for a, b in re.findall(rf"{_A_DAY}\s*(?:-|\u2013|\u2014|to\b|through\b|thru\b)\s*{_A_DAY}", said):
            first, last = _WEEK.index(a), _WEEK.index(b)
            days |= {(first + i) % 7 for i in range((last - first) % 7 + 1)}
        days |= {_WEEK.index(d) for d in re.findall(_A_DAY, said)}
    return days


def _says_weekend(option: str) -> bool:
    return "weekend" in norm(option) or bool(_shift_days(option) & {5, 6})


# The availability grid's times of day a shift's name takes
_SHIFT_TIMES = {"morning": ("morning",), "day": ("morning", "afternoon"), "1st": ("morning", "afternoon"),
                "first": ("morning", "afternoon"), "afternoon": ("afternoon",), "evening": ("evening",),
                "swing": ("evening",), "2nd": ("evening",), "second": ("evening",), "night": ("overnight",),
                "overnight": ("overnight",), "graveyard": ("overnight",), "3rd": ("overnight",),
                "third": ("overnight",)}


def _grid_covers(grid: dict[str, set[str]], option: str) -> bool:
    """Does the availability grid tick this shift's time of day, on the days it names (none named: the weekend's for
    a weekend shift, else Monday to Friday)?"""
    name = norm(re.sub(r"[(\[][^)\]]*[)\]]", " ", option))
    times = {t for w in name.split() for t in _SHIFT_TIMES.get(w.removesuffix("s"), ())}
    days = _shift_days(option) or ({5, 6} if "weekend" in name else set(range(5)))
    return all(times <= grid[_DAYS[d]] for d in days)


def _every_shift(field: dict, prof: Profile) -> list[str] | None:
    """Every choice of a tick list of shifts, for an answer of any shift; None (the group is asked) where the list
    offers anything else, takes one only, has a weekend the person hasn't said Yes to, or a shift their availability
    grid leaves out."""
    options = [o for o in field.get("options") or [] if not is_empty_value(o)]
    if re.search(r"\b(?:(?:select|choose|pick|check|tick) (?:only )?one|only one)\b", norm(field.get("label") or "")):
        return None
    if len(options) < 2 or not all(
            all(_HOURS_OR_DAYS.fullmatch(said) for said in re.findall(r"[(\[]([^)\]]*)[)\]]", o))
            and _SHIFT_CHOICE.fullmatch(norm(re.sub(r"[(\[][^)\]]*[)\]]", " ", o))) for o in options):
        return None
    grid = _availability_grid(prof.get("preferences.availability"))
    if grid is not None and not all(_grid_covers(grid, o) for o in options):
        return None
    if any(_says_weekend(o) for o in options):
        said = {i.get("bank"): polarity(str(i.get("answer"))) for i in _listed(prof.get("answers"))
                if isinstance(i, dict) and i.get("bank") in ("weekends", "open_availability")}
        if said.get("weekends") is not True or said.get("open_availability") is False \
                or grid is not None and not all(grid[d] >= set(_TIMES[:3]) for d in _DAYS):
            return None
    return options


def _renamed_ticks(field: dict, prof: Profile, job: dict | None, unmatched: list[Answer] | None) -> Answer | None:
    """The answer for a tick, or ticks, the form reader renamed from a page's heading or a button's words (`heading`):
    only what the person answered to this very question before. The profile's rules had only the old name to read, which
    said nothing, and an answer kept under it was another question's."""
    if named_by_its_choices(field):
        return None  # (what it asks isn't known)
    raw = _without_notes(field.get("label") or "")
    ans = _answer_bank(prof, raw, job, field=field)
    if ans is None:
        return None
    if field.get("kind") == "checkbox":
        pol = polarity(ans.value)
        return None if pol is None else Answer(pol, ans.rule)
    return _choose_from_options(field, prof, job or {}, ans, field.get("kind", "text"), norm(clean_label(raw)),
                                norm(field.get("section")), unmatched)


# Rules that leave a question to the person on purpose (their getter answers None whatever the profile says): the
# common questions' answers never take it either
_LEAVE_IT = {"other_salary", "relocation_help", "relocating_now", "shift_before", "hourly_pay", "hourly_other"}
# ... but one, which takes a common answer that says it is by the hour, and no other
_HOURLY_ONLY = frozenset({"hourly_salary"})
_OTHER_UNIT = re.compile(r"\b(?:year\w*|annual\w*|annum|yr|months?|monthly|weeks?|weekly|bi ?weekly|wk|mo|days?|"
                         r"daily|shifts?|pay ?periods?|diem|fortnight\w*|pay ?checks?|"
                         r"salar\w*)\b|\d ?k\b|\d,\d{3}", re.I)


def _by_the_hour(ans: Answer, field: dict) -> Answer | None:
    """A kept pay as an hourly question's answer: one that says it is by the hour ("$28 per hour", "$28/hr") and names
    no other unit, as it was written, or as its figure alone for a number box. None for any other."""
    said = str(ans.value)
    if not re.search(r"(?:/|\b(?:per|an|a))\s*(?:hr|hour)\b|\bhourly\b", said, re.I) or not re.search(r"\d", said) \
            or _OTHER_UNIT.search(said):
        return None
    if field.get("numeric") or field.get("input_type") == "number":
        figure = _one_number(said, "hourly_pay")
        return Answer(figure, ans.rule) if figure else None
    return ans


# A kept pay that says it is by the hour or by the year, and one that says another unit
_UNIT_SAID = re.compile(r"(?:/|\b(?:per|an|a))\s*(?:hr|hour|yr|year|annum)\b|\b(?:hourly|yearly|annual(?:ly)?)\b", re.I)
_NEITHER_UNIT = re.compile(r"\b(?:months?|monthly|weeks?|weekly|bi ?weekly|wk|mo|days?|daily|shifts?|pay ?periods?|"
                           r"diem|fortnight\w*|pay ?checks?)\b", re.I)
# A note beside a pay question that makes it another one
_OTHER_PAY_NOTED = re.compile(r"\b(?:current\w*|present\w*|past|previous\w*|last|prior|former|recent|minimum|lowest|"
                              r"maximum|highest|overtime)\b", re.I)


def _takes_kept_pay(field: dict, label: str) -> str:
    """Which unit a box takes of the pay the person gave the common question: "hour" for the plain question about the
    hourly pay (hourly_pay's own, in its own kinds of box), "either" for the one that takes a yearly or an hourly figure
    in a box for words, where the kept words say which ("$25 per hour"); never a number box, which can't say it. ""
    for any other question about an hourly figure: the person's."""
    if _OTHER_PAY_NOTED.search(label):
        return ""
    kind, said = field.get("kind", "text"), norm(clean_label(_EITHER_UNIT.sub(" or ", _without_notes(label))))
    number = kind == "number" or bool(field.get("numeric")) or field.get("input_type") == "number"
    if kind in ("text", "number") and re.search(_HOURLY_ASKED, said):
        return "hour"
    return "either" if kind in ("text", "textarea") and not number and _EITHER_ASKED.fullmatch(said) else ""


def _kept_pay(prof: Profile, field: dict, takes: str) -> Answer | None:
    """The common question's pay for a box that takes it (_takes_kept_pay), whatever its wording; None where the kept
    one doesn't say, in words, a unit the box takes."""
    entry = next((e for e in config._bank_entries() if e["id"] == "desired_pay"), None)
    said = _bank_said(prof, "desired_pay")
    if entry is None or said is None:
        return None
    ans = Answer(said, f"answers[{entry['match']}]")
    if takes == "hour":
        return _by_the_hour(ans, field)
    if prof.get("preferences.desired_hourly") not in (None, ""):
        return None  # (the profile's own by the hour, which the hourly box takes: never two figures on one form)
    return ans if re.search(r"\d", said) and _UNIT_SAID.search(said) and not _NEITHER_UNIT.search(said) else None


def _bank_said(prof: Profile, bank_id: str) -> str | None:
    """The person's own kept answer to one of the common questions, by its id; None where they gave none."""
    for item in _listed(prof.get("answers")):
        if isinstance(item, dict) and item.get("bank") == bank_id and item.get("answer") not in (None, ""):
            return str(item["answer"])
    return None


def _is_adult(prof: Profile) -> bool:
    """Has the person said they are 18 or older: in their profile, or to the common question about 18 or 21? Never
    where the profile says they aren't."""
    over_18 = _fact(prof, "work_authorization.over_18")
    if over_18 is not None:
        return over_18
    return _fact(prof, "work_authorization.over_21") is True or any(
        polarity(_bank_said(prof, i)) is True for i in ("adult", "adult_21"))


def _not_asked(prof: Profile, entry: dict) -> bool:
    """Is a common question one the person isn't asked while they haven't answered it (question_bank.yaml's
    all_of, minors_only, hourly_only and job_held_only)?"""
    return bool(entry.get("all_of")) or bool(entry.get("minors_only")) and _is_adult(prof) \
        or bool(entry.get("hourly_only")) and config.desk_setup()["path"] != "hourly" \
        or bool(entry.get("job_held_only")) and not _holds_a_job(prof)


def _holds_a_job(prof: Profile) -> bool:
    return any(isinstance(e, dict) and still_held(e) for e in _listed(prof.get("work_history")))


# A list's range of hours a week, as its choice words it (its "hours" and "per week" taken out first)
_HOURS_RANGES = (
    (re.compile(r"(\d+)\s*(?:\+|or more|and (?:over|above|up))"), lambda h, a: h >= a),
    (re.compile(r"(\d+)\s*(?:or (?:under|less|fewer|below)|and under)"), lambda h, a: h <= a),
    (re.compile(r"up to (\d+)"), lambda h, a: h <= a),
    (re.compile(r"(?:under|less than|fewer than) (\d+)"), lambda h, a: h < a),
    (re.compile(r"(?:over|more than) (\d+)"), lambda h, a: h > a),
    (re.compile(r"(\d+)\s*(?:-|\u2013|\u2014|to)\s*(\d+)"), lambda h, a, b: a <= h <= b),
    (re.compile(r"(\d+)"), lambda h, a: h == a))


def _range_holding(hours: float, options: list) -> str | None:
    """The one choice of a list of ranges of hours that holds this number; None where none or two do, or where any
    choice isn't a range this reads (it might hold the number too)."""
    holding = []
    for option in options:
        if not isinstance(option, str) or _PLACEHOLDER_CHOICE.fullmatch(norm(option)):
            continue
        said = re.sub(r"\b(?:hours?|hrs?)\b\.?(?:\s*(?:per|a|/)\s*(?:week|wk)\b)?", " ", option.lower()).strip()
        for pattern, holds in _HOURS_RANGES:
            if m := pattern.fullmatch(" ".join(said.split())):
                if holds(hours, *map(int, m.groups())):
                    holding.append(option)
                break
        else:
            return None
    return holding[0] if len(holding) == 1 else None


# A note on a kind of work that says it again, or only its hours: "(FT)", "(40 hours)", "(less than 30 hours/week)"
_HOURS_NOTE = re.compile(r"\((?:ft|pt|(?:(?:less than|under|up to|over|more than|at least|about) )?\d+"
                         r"(?: ?(?:-|to) ?\d+)? ?\+? ?(?:hours?|hrs?)(?: ?(?:/|per|a) ?(?:week|wk))? ?\+?)\)")


def _kind_of_work(words: Any) -> str:
    """A choice's kind of work whatever its spelling: "Full-time employment", "Full Time (40 hours)", "Regular Full
    Time" and "FT" are "fulltime". A bracket that says anything but hours stays, and makes it another kind."""
    def note(m: re.Match) -> str:  # ("(50+ hours)" and "(over 40 hours)" say more than full time does)
        most = 40 if "+" in m[0] else 39
        longer = re.search(r"over|more|\+", m[0]) and int(re.findall(r"\d+", m[0])[0]) > most
        return m[0] if longer else " "

    said = _HOURS_NOTE.sub(note, str(words).lower())
    said = " ".join(re.sub(r"[^a-z0-9]+", " ", said).split())
    said = re.sub(r"^(?:i am looking for|open to|regular) ", "", said)
    said = re.sub(r" (?:employment|position|work|schedule|job|only|employee|hours|regular)$", "", said).replace(" ", "")
    return {"ft": "fulltime", "full": "fulltime", "pt": "parttime", "part": "parttime"}.get(said, said)


def _by_its_entry(prof: Profile, field: dict, label: str, ans: Answer) -> Answer | None:
    """A common question's answer as its entry says it goes (question_bank.yaml): none for a job_held_only one once no
    job is held, nor a no_only one's Yes; a numeric one as the number in a box to type in, or the one range of a list
    that holds it, and only where no note was read out of the label."""
    entry = next((e for e in config.question_bank() if ans.rule == f"answers[{e['match']}]"), {})
    if entry.get("job_held_only") and (not _holds_a_job(prof)
                                        or field.get("numeric") or field.get("input_type") == "number"):
        return None  # (nor a length of notice in words into a number box, whose unit isn't known)
    if entry.get("no_only") and polarity(str(ans.value)) is not False:
        return None  # (a Yes to having a record: asked each time, never given by itself)
    if entry.get("id") == "start_date":
        section = norm(field.get("section"))
        bare = norm(clean_label(label))
        if bare == "date available" and _OTHER_DAY.search(section) \
                or _BARE_START.fullmatch(bare) and _OTHER_DAYS_PART.search(section):
            return None  # (a bare "Date available" under "Interview": that day, not the day to start work)
        own = prof.get("preferences.earliest_start")
        if own not in (None, "") and not _gone_by(own):
            return _dated(field, Answer(own, ans.rule))  # (the profile's own first, as for every other wording of it)
    if entry.get("id") == "schedule_type" and field.get("kind", "text") in _CHOICE_KINDS:
        # only the choice that is the answer itself: never one that says more ("Full Time Temporary", "Full or Part
        # Time"), which a looser match would pick
        options = field.get("options") or []
        same = [o for o in options if isinstance(o, str) and _kind_of_work(o) == _kind_of_work(ans.value)]
        same = [o for o in same if norm(o) == norm(ans.value)] or same  # (the very words, beside another spelling)
        if len(same) != 1:
            return None
        # ("Regular Full Time" beside "Full Time Temporary" is a choice of its own, the person's to make)
        if re.search(r"\bregular\b", same[0], re.I) and any(
                o != same[0] and _kind_of_work(ans.value) in re.sub(
                    r"[^a-z]", "", re.sub(r"\bft\b", "fulltime", re.sub(r"\bpt\b", "parttime", str(o).lower())))
                for o in options):
            return None
        return ans if choose_option(ans.value, options) == same[0] else Answer(same[0], ans.rule)
    if not entry.get("numeric"):
        return ans
    hours = _one_number(ans.value, "hours_per_week")
    if hours is None or norm(_without_notes(label)) != norm(label) \
            or _OTHER_HOURS.search(_section_words(field.get("section"))):
        return None
    if field.get("kind", "text") not in _CHOICE_KINDS:
        return Answer(hours, ans.rule)
    choice = _range_holding(float(hours), field.get("options") or [])
    return None if choice is None else Answer(choice, ans.rule)


def _implied(prof: Profile, entry: dict) -> str | None:
    """The answer to a common question that another answer of the person's already gives (the entry's no_from, yes_from
    and all_of: question_bank.yaml), worked out each time and never written down; None where they answered the entry
    itself (theirs wins) or nothing of theirs says it."""
    if _bank_said(prof, entry["id"]) is not None:
        return None
    for path in entry.get("no_from") or []:  # (the first fact that says anything decides: the narrower comes first)
        said = _fact(prof, path)
        if said is not None:
            return "No" if said is False else None
    if any(_says_yes(prof, i) for i in entry.get("yes_from") or []):
        return "Yes"
    parts = [polarity(_bank_said(prof, i)) for i in entry.get("all_of") or []]
    if False in parts:
        return "No"
    return "Yes" if parts and all(p is True for p in parts) else None


def _plain_age_question(label: str, age: int) -> bool:
    """Is a label nothing but "are you N or older", with at most a note that says the same age again? An age the person
    didn't answer themselves (yes_from) goes to no other wording: "are you less than N", "a minor aged 16 or 17" and
    "N years of age? Do you ...?" take a Yes to mean something else."""
    years = r"(?:\s+years?(?:\s+of\s+age|\s+old)?)?"
    again = (rf"(?:applicants|candidates)\s+under\s+(?:the\s+)?(?:age\s+(?:of\s+)?)?{age}{years}\s+"
             r"(?:are\s+not\s+eligible"
             r"(?:\s+for\s+(?:hire|employment)|\s+to\s+be\s+hired)?|cannot\s+be\s+hired|will\s+not\s+be\s+"
             r"(?:hired|considered))\s*\.?")
    return re.fullmatch(rf"\s*are\s+you\s+(?:at\s+least\s+)?{age}{years}(?:\s+or\s+(?:older|over))?\s*\??"
                        rf"(?:\s*\(\s*{again}\s*\))?\s*\*?\s*", label, re.I) is not None


# The age each of the common age questions asks (question_bank.yaml), oldest first
_AGES = {"adult_21": 21, "adult": 18, "age_16": 16}


def _says_yes(prof: Profile, bank_id: str) -> bool:
    """Did the person answer Yes to an age question, with nothing of theirs against it: the profile saying they aren't
    that old (over_18, over_21), or their own No to a younger age?"""
    age = _AGES.get(bank_id, 0)
    if polarity(_bank_said(prof, bank_id)) is not True:
        return False
    if age >= 18 and _fact(prof, "work_authorization.over_18") is False \
            or age >= 21 and _fact(prof, "work_authorization.over_21") is False:
        return False
    return not any(polarity(_bank_said(prof, i)) is False for i, younger in _AGES.items() if younger < age)


def _line_answers(prof: Profile, entry: dict) -> bool:
    """Does the profile's own line (the entry's from_profile) answer the question? A range of hours ("25-35") doesn't
    say the one number it asks for: the card still asks, and its answer leaves the range as the person wrote it."""
    value = prof.get(entry["from_profile"]) if entry.get("from_profile") else None
    return value not in (None, "") and (not entry.get("numeric") or _one_number(value, "hours_per_week") is not None)


def _own_line(prof: Profile, label: str) -> Answer | None:
    """The profile's own line for a common question that has one (the entry's from_profile): it is that question's one
    answer, whatever was once kept from the card."""
    for entry in config._bank_entries():
        if (path := entry.get("from_profile")) and re.search(entry["match"], label, re.I):
            if _line_answers(prof, entry):
                return Answer(str(prof.get(path)), f"answers[{entry['match']}]")
    return None


def _implied_answer(prof: Profile, label: str, whole: str) -> Answer | None:
    """_implied for a box's question: the answer of the first common question whose pattern takes its words. `whole`:
    the label as the box has it, its notes too: an age worked out goes by all of it (_plain_age_question)."""
    for entry in config._bank_entries():  # (the entries alone: this is asked of every box nothing else answers)
        if re.search(entry["match"], label, re.I) and (said := _implied(prof, entry)) is not None:
            if entry.get("yes_from") and not _plain_age_question(whole, _AGES[entry["id"]]):
                continue
            return Answer(said, f"answers[{entry['match']}]")
    return None


def _plain_entry(rule: str) -> bool:
    """Is an answer a `plain: true` common question's (question_bank.yaml): one for the plain question alone?"""
    return rule.startswith("answers[") and any(
        q.get("plain") and f"answers[{q['match']}]" == rule for q in config.question_bank())


def _only_exact(field: dict, ans: Answer) -> Answer | None:
    """A plain Yes or No in a list: only the choice that is that answer, word for word ("Yes", never "Yes, every
    weekend" or "Yes - 25%"); none such, or a list whose choices aren't known (a search prompt read closed), and it's
    asked, so nothing reaches the browser to be matched more loosely. Any other box: the answer as it is."""
    if field.get("kind", "text") not in _CHOICE_KINDS - {"checkbox"}:
        return ans
    same = [o for o in field.get("options") or [] if norm(o) == norm(ans.value)]
    return Answer(same[0], ans.rule) if len(same) == 1 else None


def _left_on_purpose(raw_label: str, rules: Collection[str] = _LEAVE_IT) -> bool:
    label = norm(clean_label(_EITHER_UNIT.sub(" or ", _without_notes(raw_label))))
    return any(name in rules and re.search(pattern, label) for name, pattern, *_ in RULES)


# A box asking for an explanation or details, not a yes or no
_EXPLAIN = re.compile(r"\b(explain\w*|explanation|describe|description|details?|elaborate|tell us|list (them|all|each)|"
                      r"provide (more )?(information|details|context))\b")
# A form's block about one past job or school, whose questions are that job's or school's, never the person's
# answers in general ("Were you terminated?", "Which shift did you work?" in Work Experience 2)
_PAST_BLOCK = re.compile(r"experience|employment|employer|work history|job \d|position \d|education|school|"
                         r"college|universit|training|licen[cs]e|certification", re.I)


def _resolve_field(field: dict, prof: Profile, job: dict | None = None, file_inputs_on_page: int = 1,
                   unmatched: list[Answer] | None = None) -> Answer | None:
    job = job or {}
    kind = field.get("kind", "text")
    asked = _AGE_NOTE.sub("", field.get("label") or field.get("name") or "")
    raw_label = _without_notes(asked)
    label = norm(clean_label(_EITHER_UNIT.sub(" or ", raw_label)))
    if kind == "password":
        return None

    if high_school_study(field, prof):
        return _high_schools_study(field, prof, job)
    handled, ans = _resolve_entry(field, prof)
    if handled:
        if ans is None or ans.value == SKIP or kind == "checkbox":
            return ans
        if isinstance(ans.value, bool):
            ans.value = "Yes" if ans.value else "No"
        if kind in {"select", "radio_group", "listbox", "checkbox_group", "combobox"} and field.get("options"):
            chosen = choose_option(ans.value, field["options"], names=is_name_rule(ans.rule),
                                   major=degree_major(ans.rule, prof))
            if chosen is None and field.get("phenom") and _date_part(field) == "month" \
                    and str(ans.value).isdigit():  # ("March" for "03")
                named = [o for o in field["options"] if month_named(o) == int(ans.value)]
                chosen = named[0] if len(named) == 1 else None
            if chosen is None and field.get("search"):
                return ans  # a search prompt (Workday's School) lists only some: the fill searches it
            return Answer(chosen, ans.rule) if chosen else None
        return ans

    if kind == "file":
        return _resolve_file(field, prof, job, file_inputs_on_page, label)
    if kind == "checkbox":
        return _resolve_checkbox(field, prof, job, raw_label)

    ans = _answer_bank(prof, raw_label, job, field=field)
    if ans is None and (age := _age_choice(field, prof)) is not None:
        return Answer(age, "age")
    if kind in ("text", "textarea") and _asks_an_id(asked):
        # a box asking an ID: the person's at this employer whose words name it so (employer_id_box,
        # id_names_this_employer) takes their answer kept for it (_answer_bank) or the profile's employee_ids for it;
        # one whose words may name another organization's, another employer's (a past job's block, another named),
        # someone else's (a reference's, a friend's) only an answer to it that's no ID kept for an employer. Never
        # another rule's: a Yes or No for its "if previously employed by the company", a number of the profile's
        if ans is None and employer_id_box(field, job, prof) is True and id_names_this_employer(field, job) \
                and (kept := _employee_id(prof, job)):
            ans = Answer(kept, "employee_id")
        return ans
    if ans is None and not anothers_section(field.get("section")) \
            and (choice := _export_choice(field, prof, label)) is not None:
        return Answer(choice, "export_status")  # (before the never-guess: the two lists' own words say the choice)
    if ans is None and _NEVER_GUESS.search(label):
        return None
    section = norm(field.get("section"))
    # (a longer label whose name, before its note, says it is that date too: "Applicant Signature Date (please use
    # MM/DD/YYYY format)", "Signature date - enter today's date"; a long question that mentions a date signed further on
    # asks another day. So does a bare "Date" in a block about something else, and a long label whose words name
    # something else signed or another day, "Date signed (if you signed a non-compete with your current employer)";
    # its employment application is the form itself)
    head = norm(re.split(r"\s+[-–—]\s+|[(:,;]", clean_label(raw_label), maxsplit=1)[0])
    this_form = label.replace("employment application", "application")
    if ans is None and kind == "text" \
            and (len(label) <= 45 and _SIGNED_DATE.search(label)
                 or head != "date" and len(head) <= 45 and _SIGNED_DATE.search(head)) \
            and not (_OTHER_EVENT.search(section) if label == "date"
                     else len(label) > 45 and (_OTHER_EVENT.search(this_form) or _OTHER_SIGNING.search(label))):
        return Answer(_today_for(field), "signed_date")
    someone_else = _SOMEONE_ELSE.search(f"{label} {_section_words(field.get('section'))}") \
        or _OTHER_PARTY_LABEL.search(label) \
        or _OTHER_PARTY_SECTION.search(section) or _ROLE_PARTY.search(norm(re.sub(r"\([^)]*\)", " ", raw_label))) \
        or _ROLE_SECTION.search(section) or _NOT_THEIR_OWN_SECTION.search(section) \
        or _ANOTHERS_DETAILS.search(section) or another_persons(field.get("section")) or _named_for_another(raw_label)
    if ans is None and _METRO_SECTION.search(section) and _METRO_PART.fullmatch(label) and not someone_else \
            and not re.search(r"\b(prefer|desired|willing|like to work|relocat)", f"{section} {label}"):
        # Taleo's "Closest Metropolitan City": its Region list is cities (Kforce's, live run 12, Oct 2026: Anthem,
        # Bisbee, ... Chandler): the profile's city, not its state, which the list doesn't have
        city = prof.get("personal.address.city")
        if not city:
            return None  # (never the state the rules below would give: the list is cities)
        ans = Answer(city, "personal.address.city")
    if ans is None and kind in _SOURCE_LISTS and _BARE_CHOICE.fullmatch(label) and _HEARD_SECTION.search(section) \
            and not _someone_elses_source(label, section):
        # (how the person heard of the job, asked by the words over its list: the profile's, as its label would)
        heard = prof.get("preferences.how_did_you_hear")
        if not heard:
            return None
        ans = Answer(heard, "how_heard")
    if ans is None and kind in _CHOICE_KINDS - {"checkbox"} and (none := _plans_none(field, prof)):
        return Answer(none, "background.plans")  # (one of its own choices, as it reads)
    if ans is None and kind in _CHOICE_KINDS - {"checkbox"} and field.get("options") and not someone_else:
        # "Have you ever worked for any of these?" among them and a none (before the rule of working for this one)
        listed, named = _worked_for_listed(field, prof, job)
        if listed:
            return Answer(named, "work_history") if named is not None else None
    if ans is None and kind in ("text", "textarea") and not someone_else and _names_street_line(raw_label):
        # (before the rules, which read only a short label: Five Below's street box says at length what not to put in)
        ans = Answer(config.whole_address(*prof.home_address), "address1")
    if ans is None:
        left, ans = _rule_answer(field, prof, job, kind, asked, raw_label, label, someone_else)
        if left:
            return None
    if ans is None and kind in _CHOICE_KINDS - {"checkbox", "checkbox_group"} and not someone_else \
            and (outside := _not_staff_choice(field, prof, job)):
        # (one of its own choices, as it reads; only where no rule took the question)
        return Answer(outside, "work_history")
    if ans is None and kind in _CHOICE_KINDS and field.get("options") and _INSTRUCTION_ONLY.match(label) \
            and (_POINTS_AT_CHOICES.search(label) or not someone_else
                 and not anothers_section(field.get("section")) and _only_protected_veteran(field)):
        ans = _topic_from_options(field["options"], prof, job)
    if (ans is None and kind == "text" and field.get("autocomplete") and not someone_else
            and _BARE_NUMBER.fullmatch(label)):
        # a box the site marks as a phone's that says no more than "Number" (iCIMS's, beside its Phone
        # Country Code): the profile's phone, without its dial code where the site asks for the national number
        national = field["autocomplete"] != "tel"
        ans = Answer(_phone(prof, job, "phone number without country code" if national else "phone number"), "phone")
    if ans is not None and ans.rule == "phone" and kind in ("select", "listbox", "combobox") \
            and _a_code_list(field):
        # (Oracle's list of country codes, labelled "Phone Number" as the number's box beside it is)
        ans = Answer(_phone_code(prof, job), "phone_code")
    if ans is None or ans.value is None or ans.value == "":
        return None
    if ans.rule == "address1" and _UNIT_AFTER_COLON.search(raw_label):
        return None  # ("Street Address: Apartment, suite, unit": the unit's box or the street's, the page doesn't say)
    if ans.rule == "address1" and (field.get("unit_box") or field.get("other_home")
                                   or _UNIT_LEFT_OUT.search(raw_label)):
        ans.value = prof.home_address[0]  # (the unit has a box of its own, isn't that address's, or is to be left out)
    if ans.rule == "address2" and re.search(_ADDRESS_PART, norm(raw_label)) \
            and not re.search(r"\b(?:apartment|apt|suite|ste|unit)\b", norm(raw_label)):
        return None  # ("Address 2 (County)", "Address Line 2 (City, State, Zip)": another part of the address)
    if ans.rule == "address2" and field.get("not_own_unit"):
        return None  # (with_address: not the box beside the person's own street: whose unit it asks is theirs to say)
    if ans.rule == "address2" and field.get("unit_above") and not field.get("required"):
        return Answer(SKIP, ans.rule)  # (the street's box shows the two together)

    if ans.rule == "expected_grad" and ans.value == NOT_ATTENDING and not field.get("options"):
        # (a list's choice, not a date: a box for the date is left empty or the person's: the review of Oct 15)
        return None

    if not _fits_box(ans, kind, label):
        return None
    if isinstance(ans.value, bool):
        ans.value = "Yes" if ans.value else "No"
    if ans.rule in {"transportation", "availability", "open_availability"}:
        return _only_exact(field, ans)  # (the plain question's Yes or No: never "Yes, I have a car")
    if ans.rule in {"state", "home_state"} and re.search(r"\babbreviat", label) and not field.get("options"):
        # ("Please use the state abbreviation format, i.e. AZ")
        ans.value = next((k for k, v in US_STATES.items() if norm(v) == norm(ans.value)), ans.value)

    return _choose_from_options(field, prof, job, ans, kind, label, section, unmatched)


# A box named as a street line by the words before its colon ("Address Line 1 (Street Address): Enter your house or
# building number and street name only ... Don't include your city, state, or ZIP code"). Never a bare "Address:", which
# may ask the whole address, nor a second line's
_STREET_LINE = re.compile(r"(?:(?:home|mailing|current|residential|permanent) )?"
                          r"(?:address(?: line)? 1(?: street(?: address)?)?|street address(?:(?: line)? 1)?)")


# The parts of an address that aren't its street, and what a street line's help says of leaving them out of it ("Don't
# include your city, state, or ZIP code"): those parts alone ("without abbreviations, city and state included" asks for
# them)
_NOT_STREET = (r"(?:city|town|state|province|county|country|zip|postal|apartment|apt|suite|unit|line 2|address 2)\b"
               r"(?: (?:codes?|numbers?|names?)\b)?")
_LEFT_OUT = re.compile(r"(?:\b(?:do not|don'?t|not|never) (?:include|enter|add|put|type|list|give)"
                       r"|(?<!not )(?<!n't )(?<!dont )(?<!never )\b(?:leave out|omit|exclude)|\bwithout)"
                       rf"(?:(?:\W+(?:your|the|an?|any|or|and|nor))*\W+{_NOT_STREET})+")
_UNIT_AFTER_COLON = re.compile(r"^[^:]*:\s*(?:apartment|apt|suite|ste|unit)\b", re.I)
# ... and that the unit is one of them
_UNIT_LEFT_OUT = re.compile(
    r"(?:\b(?:not|never) (?:include|enter|add|put|type|list|give)|\bdon['\u2019]?t (?:include|enter|add|put|type|list|"
    r"give)|\bwithout|\bomit|\bexclude|\bleave out)\b[^.;!?]*\b(?:apartment|apt|suite|unit)\b", re.I)
# ... an example of a street line; and that a P.O. box won't do, or that the box is required
_STREET_EXAMPLE = re.compile(r"\b(?:e\.? ?g\b\.?|i\.? ?e\b\.?|for example|example|such as)[\s:,]*\d+(?: [a-z.]+){1,3}?"
                             r" (?:st|street|ave|avenue|rd|road|dr|drive|ln|lane|blvd|boulevard|way|ct|court)\b\.?")
_STREET_NOTE = re.compile(r"\bno p\.? ?o\.? box(?:es)?\b|"
                          r"\bp\.? ?o\.? box(?:es)? (?:(?:is|are) )?not (?:accepted|allowed|permitted)\b|"
                          r"\b(?:these fields are|this field is) (?:mandatory|required)\b")
# ... and the only words the rest of it may hold: any other may ask for another street than the one the person lives on
# now (a home before it, a parent's, an employer's), or for more than a street
_STREET_HELP = frozenset("please enter type provide your the current house building street number name and or only in "
                          "this here box field line".split())


def _names_street_line(label: str) -> bool:
    """Do the words before a label's colon name the street line, with help after it that is about the street alone: it
    asks for a number and a street's name, or says which parts of an address to leave out, and says nothing else? Any
    other help may ask for something else (a home before this one, a parent's street, every address of seven years)."""
    head, colon, help_ = label.partition(":")
    if not colon or _STREET_LINE.fullmatch(norm(clean_label(head))) is None:
        return False
    said = help_.lower().replace("\u2019", "'")
    rest = _LEFT_OUT.sub(" ", said)
    words = set(re.findall(r"[^\W_]+|\?", _STREET_NOTE.sub(" ", _STREET_EXAMPLE.sub(" ", rest))))
    return (rest != said or {"number", "street", "name"} <= words) and words <= _STREET_HELP


# A file box for a job-matching feature, by its own label: "Upload ... your resume here to get recommended jobs",
# "... to see job recommendations", "find jobs that match your skills", "get matched to jobs". Never its section, nor
# "skills that match the job's requirements" (an application's: the review)
_JOB_MATCHING = re.compile(r"\b(?:recommended jobs?|jobs? recommendations?|recommend(?:s|ed)? (?:you )?jobs?"
                           r"|find (?:jobs?|roles?|positions?|openings?) (?:that )?(?:match|fit)"
                           r"|get matched (?:to|with) (?:jobs?|roles?|positions?|openings?))\b")


def _resolve_file(field: dict, prof: Profile, job: dict, file_inputs_on_page: int, label: str) -> Answer | None:
    """A file box's answer: the resume or the cover letter, the profile's transcripts, reference list or certificates
    for a box asking for those (_extra_document), or SKIP for a box that reads the resume to fill the form in (`label`:
    the box's own, normalised). A box whose label names a document is answered by its label alone (_file_words)."""
    if documents_asked(field):
        return _extra_document(field, prof, job)
    where = _file_words(label, norm(field.get("section")))
    # A box that reads the resume to fill the form in ("Import your profile from resume" on
    # TI's and onsemi's Oracle), beside the one that attaches it: the site would refill the
    # form from its own reading while the desk fills it, so only the attachment gets it
    # (by its label or its section: a "Resume" box under "Autofill your application with your resume")
    if file_inputs_on_page > 1 and re.search(r"\b(import|autofill|auto fill|parse|populate)\b",
                                             f"{label} {norm(field.get('section'))}"):
        return Answer(SKIP, "documents.resume")
    # A box that reads the resume to recommend jobs (Edward Jones' Oracle job list: "Upload or drag and drop your
    # resume here to get recommended jobs based on your skills and experience", the run of Dec 21): that's a
    # job-matching feature, not an application, so it's never given the resume, even as a page's only upload
    if _JOB_MATCHING.search(label):
        return Answer(SKIP, "documents.job_matching")
    # (a page's one upload, in a section for both, "Resume/CV and Cover Letter": the resume goes in it, as a
    # person would put it there: Arizona State University's Workday, the full run of Oct 12)
    # (only a section named for both alike, never one for a cover letter that mentions the resume: "Cover Letter
    # (and resume if not uploaded)", "Your resume was already imported", the review's)
    section = norm(field.get("section"))
    both = (file_inputs_on_page == 1 and not re.search(r"cover", label)
            and re.search(r"\b(resume|cv)\b (and|or)? ?(cover letter)$|^(resume|cv)( cv)? (and|or) cover letter\b",
                          section)
            and not re.search(r"\b(if|optional|already|instead|only)\b", section))
    if re.search(r"cover", where) and not both:
        path = _document(prof, job, "cover_letter")
        return Answer(path, "documents.cover_letter") if path else None
    named = re.search(r"resume|cv|curriculum", where)
    if named or file_inputs_on_page == 1 and not _OTHER_DOCUMENT.search(where):
        path = _document(prof, job, "resume")
        return Answer(path, "documents.resume") if path else None
    return None


def _file_says(path: str, words: re.Pattern[str]) -> bool:
    """Does a file's name say it's of a kind (its words in the name: "cert.pdf", "Food_Handler_Card.pdf")?"""
    return bool(words.search(re.sub(r"[^a-z0-9]+", " ", Path(path).stem.lower())))


def _extra_document(field: dict, prof: Profile, job: dict) -> Answer | None:
    """A box asking for the profile's transcripts, reference list or certificates (documents_asked): the files of
    what it names, each kind in the order it names them, each list most recent first. A box that takes several files
    (`multiple`: Workday's) gets every one; one that takes one, the first.
    Certificates hold three kinds (diplomas, licenses, certificates proper: _certificate_kinds, where "certificate"
    beside a diploma's word is that diploma's noun: "GED certificate", "Certificate of Degree"):
      - a box naming a diploma (a degree, a GED) or a license anywhere takes only a file whose name says it's that
        ("High school diploma or GED certificate" takes diploma.pdf, never cert.pdf nor OSHA30.pdf); where it names a
        certificate as a kind of its own too ("Degree or certificate", "Licenses/Certifications"), a box that takes
        several also takes the files whose names say they're certificates, never one whose name says no kind;
      - a box for certificates alone takes a file whose name says it's one, or says no kind at all (OSHA30.pdf, a
        certificate proper): in a box that takes one file, the first whose name says it's a certificate, else the one
        whose name says nothing, if it's the only such.
    A box that names which one it wants, in the words beside its kind's ("Food Handler Certificate", "Nursing license",
    "Certificate of Achievement in Welding"), takes only a file whose name says that too. Its rule names the documents
    given ("documents.transcripts", "documents.transcripts+certificates"). None where none fits: the person's, the stop
    naming the slot to fill (pipeline's _stop_for_what_is_left)."""
    asked = documents_asked(field)
    if not asked:
        return None
    words = _box_words(field)[2]
    named: list[tuple[int, str, int, re.Pattern[str] | None]] = [  # (where, document, certificates' kind, which one)
        (m.start(), slot, -1, None) for slot in asked if slot != "certificates"
        for m in [_SLOT_WORDS[slot].search(words)] if m]
    if "certificates" in asked:
        named += [(at, "certificates", kind, which) for at, kind, which in _certificate_kinds(words)]
    named.sort(key=lambda found: found[0])
    kinds = {kind for _, slot, kind, _ in named if slot == "certificates"}
    proper_only = not kinds & {0, 1}  # (a box for certificates alone, naming no diploma and no license)
    multiple = bool(field.get("multiple"))
    found: list[tuple[str, str]] = []  # (file, its document)
    for _, slot, kind, which in named:
        files = document_files(prof, job, slot)
        if slot == "certificates":
            files = [f for f in files if which is None or _file_says(f, which)]
            fits = [f for f in files if _file_says(f, _SLOT_KINDS["certificates"][kind][1])]
            if kind == 2 and proper_only:  # (a certificate's own box: one whose name says no kind too)
                unsaid = [f for f in files if certificate_kind_unsaid(f)]
                fits += unsaid if multiple or not fits and len(unsaid) == 1 else []
            elif kind == 2 and not multiple:  # (beside a diploma or a license, in a box that takes one: theirs only)
                fits = []
            files = fits
        found += [(f, slot) for f in files]
    chosen = list(dict.fromkeys(found))
    if not chosen:
        return None
    if not multiple:
        chosen = chosen[:1]
    files = list(dict.fromkeys(f for f, _ in chosen))
    return Answer(files if len(files) > 1 else files[0],
                  "documents." + "+".join(dict.fromkeys(slot for _, slot in chosen)))


def certificate_kind_unsaid(path: str | Path) -> bool:
    """Does a certificate's file name say none of the kinds (diploma or degree, license, certificate: "OSHA30.pdf",
    "scan2.pdf")? Such a file goes only into a box for a certificate proper (_extra_document); doctor says so."""
    return not any(_file_says(str(path), says) for _, says in _SLOT_KINDS["certificates"])


_TOKEN = re.compile(r"[a-z0-9+]+")


def _certificate_kinds(words: str) -> list[tuple[int, int, re.Pattern[str] | None]]:
    """Each of the certificates' kinds a box's words name: where, which (0: a diploma, a degree, a GED; 1: a license;
    2: a certificate proper), and the words naming which one it wants, from the few words right before it ("Food
    Handler Certificate": food, handler; "IPC-A-610 certification": ipc, 610; "Copy of your Nursing License": nursing)
    and right after its "of" ("Certificate of Achievement in Welding": welding), never the box's other words ("Upload
    certifications listed in your application", "Industry certifications (e.g., CompTIA A+)"), nor everyday words
    alone (_ANY_CERTIFICATE: "Certificate of Completion"). A certificate's word beside a diploma's is that diploma's
    noun, never a certificate of its own: right after it ("GED certificate", "Degree certification", "Diploma/GED
    Certificate") or with it after its "of" ("Certificate of Degree", "Certification of degree completion",
    "certificate of high school equivalency"); one after "or" stays its own ("Degree or certificate")."""
    diploma = _SLOT_KINDS["certificates"][0][0]
    out: list[tuple[int, int, re.Pattern[str] | None]] = []
    for kind, (kind_words, _) in enumerate(_SLOT_KINDS["certificates"]):
        for m in kind_words.finditer(words):
            before = _TOKEN.findall(words[:m.start()])[-3:]
            after = _TOKEN.findall(words[m.end():])
            of = after[1:4] if after[:1] == ["of"] else []
            if kind == 2 and (before[-1:] and diploma.fullmatch(before[-1]) or any(diploma.fullmatch(w) for w in of)):
                continue
            which = list(dict.fromkeys(w.rstrip("+") for w in before + of
                                       if len(w.rstrip("+")) >= 2 and w.rstrip("+") not in _ANY_CERTIFICATE
                                       and not any(slot_words.fullmatch(w.rstrip("+"))
                                                   for slot_words in _SLOT_WORDS.values())))
            out.append((m.start(), kind, re.compile(r"\b(" + "|".join(map(re.escape, which)) + r")") if which
                        else None))
    return out


def _resolve_checkbox(field: dict, prof: Profile, job: dict, raw_label: str) -> Answer | None:
    """A single checkbox's answer (`raw_label`: its label without its notes): a yes ticks it and a no unticks it."""
    if _FILE_PICKED.match(raw_label) or _FILE_IS_RESUME.match(raw_label):
        # a list of the files on the person's record (Kforce's Taleo, the nightly of Oct 12: "You must select at least
        # one relevant file"): the profile's resume is the one for this application, and is the resume; no other file
        # (its row's file exactly the profile's resume, and the only row with that name: never a file tailored for
        # another job that shares its name, nor one whose name only holds it)
        path = _document(prof, job, "resume")
        name = Path(path).name.strip().lower() if path else ""
        row_file = str(field.get("row_file") or "").strip().lower()
        if name and row_file == name and field.get("same_file_rows") == 1:
            return Answer(True, "documents.resume")
        return None
    if declined := _DECLINE_BOX.match(clean_label(raw_label)):
        # a self-identification question's own "I decline to say" box (Nikon's UKG Pro, live run 17: "I decline to
        # say Gender" beside its Gender list): ticked when the profile's answer to that question is a decline,
        # which the list itself may not have
        ans = resolve_field({"kind": "select", "label": declined.group(1), "section": field.get("section"),
                             "phenom": field.get("phenom")}, prof, job)
        if ans is not None and ans.rule in _EEO_RULES and is_decline(ans.value):
            return Answer(True, ans.rule)
        return None
    # Single checkboxes are usually consents/attestations: leave for a person,
    # except ones the user pre-approved in the answer bank.
    # (only a yes ticks one, and a no unticks it: an answer that is neither, "Decline to self-identify" for a
    # veteran's box or "Maybe" for relocating, is no yes, and ticking it says what the person never said: the
    # mutation pass of Oct 18)
    ans = _answer_bank(prof, raw_label, job, field=field)
    pol = polarity(ans.value) if ans is not None else None
    return Answer(pol, ans.rule) if ans is not None and pol is not None else None


# Rules for an hourly job's questions that answer only the plain question: never one whose label had a note read out of
# it ("(Note: you must have a vehicle)"), nor the pay or hours of a block about another job, a school or volunteering
# (_NOT_THIS_JOB: by word pairs, so "Employment Desired", "Other Information" or "Last Step" is still the person's);
# a number box gets one plain figure (_one_number)
_PLAIN_ONLY = {"transportation", "hourly_pay", "hours_per_week", "availability", "open_availability"}
_NOT_THIS_JOB = re.compile(
    r"\b(?:current|present|most recent|recent|last|prior|previous|former|past) (?:jobs?|employers?|positions?|roles?|"
    r"employment|work)\b|\bsecond job\b|\bother (?:jobs?|employers?|employment)\b|\banother job\b|"
    r"\b(?:work|employment|job|career) history\b|\b(?:work|professional|employment) experience\b|\bpositions held\b|"
    r"\b(?:employer|company|job|position)s? \d+\b|\bvolunteer\w*|\bintern(?:ship)?s?\b|\beducation\b|\bschools?\b|"
    r"\bcolleges?\b|\buniversit\w*|\bstudents?\b")
# A section that asks other hours than the job's own: another job's, overtime's, the weekends', volunteering's
_OTHER_HOURS = re.compile(_NOT_THIS_JOB.pattern + r"|\bovertime\b|\bweekends?\b|\b(?:additional|outside|side) "
                          r"(?:jobs?|employment|work)\b|\binterns?\b")
# A figure for a number box: an hourly pay (its unit, if any, an hour's) or the hours a week (its unit, if any, a
# week's), and the most it can be
_ONE_NUMBER = {
    "hourly_pay": (re.compile(r"\s*\$?\s*(\d+(?:\.\d+)?)\s*(?:(?:/|per|an|a)\s*(?:hr|hour)|hourly)?\s*", re.I), 500),
    "hours_per_week": (re.compile(r"\s*(\d+(?:\.\d+)?)\s*(?:hours?|hrs?)?\s*(?:(?:/|per|a)\s*(?:week|wk))?\s*", re.I),
                       100)}


def _one_number(value: Any, rule: str) -> str | None:
    """A figure written as one plain number for a number box ("$18.50/hr" is "18.50", "30 hrs/week" is "30"); None
    for a range ("25-35"), another unit ("$18/week" for an hourly pay), nothing at all or too much (0, over 500 an hour
    or 100 hours a week), or anything else."""
    pattern, most = _ONE_NUMBER[rule]
    m = pattern.fullmatch(str(value))
    return m[1] if m and 0 < float(m[1]) <= most else None


# Who a yes or no asks about: the profile's facts are the person's own, so its rules read only a question put to them.
# Another's: a question whose subject is someone else ("Is your spouse authorized to work ...?", "Does anyone in your
# household ...?", "Are you and your spouse ...?", "If you have a spouse, is he or she ...?"), or a label that opens
# with them and asks the person nothing ("Spouse's citizenship"). A few rules are about others by their own words
_AUXILIARY = r"(?:am|is|are|was|were|does|do|did|has|have|had|will|would|can|could|may|should|must)"
_WHICH_OTHER = (r"(?:(?:your|their|his|her|the|any|an?|either|each|all|one|both|some|of|members?|other|current|former|"
                r"immediate|minor|legal|present|domestic|you (?:and|or)|you(?= (?:your|any) )) )")
_ANOTHERS_QUESTION = re.compile(
    rf"\b{_AUXILIARY} {_WHICH_OTHER}*(?:(?!you )\w+ )?(?:(?:{PEOPLE}|everyone|everybody|employees|fianc\w*|girlfriend|"
    r"boyfriend)\b|(?:he|she|they)\b)|"
    r"(?<!you )\b(?:anyone|anybody|someone|somebody) (?:who (?:is|are) )?(?:under|over|younger|older|at least)\b|"
    rf"^(?!.*\byou\b){_WHICH_OTHER}*(?:{PEOPLE})\b|"
    rf"\b{_AUXILIARY} (?:the |a |any )?(?:person|people|persons|someone|somebody) (?:you|who|that)\b|"
    r"\b(?:of|for) (?:you(?:rself)? (?:and|or) )?(?:your|the) (?:spouse|husband|wife|partner|child(?:ren)?|parents?|"
    r"dependents?|relatives?|family)\b")
_ABOUT_OTHERS = {"relatives", "relatives_named", "how_heard"}
# Turned round, so that the profile's Yes would say the opposite ("Are you not a U.S. citizen ...?", "Aren't you ...?",
# "Are you unable to ...?", "I am not authorized to work ..."): asked, as even a flipped answer is a guess at what the
# site takes a No for. A few rules read their question's own "not"
_NOT_IN_IT = re.compile(
    rf"\b{_AUXILIARY} (?:you|i) "
    r"(?:(?:currently|presently|now|legally|still|also|yet|either|or have you|be|ever|been|at (?:this time|present)) )*"
    r"(?:not|never|unable|unwilling|ineligible|unauthori[sz]ed|incapable|prohibited|barred|prevented|denied|refused?|"
    r"un(?:available|licensed))\b|"
    r"\b(?:is|are|was|were|does|do|did|has|have|had|wo|would|ca|could|should|must)n t (?:you|i)\b|"
    rf"(?:^you|\b(?:that|why|reason|because) you|\bi) (?:{_AUXILIARY} "
    r"(?:not|never|unable|unwilling|ineligible|unauthori[sz]ed)|"
    r"(?:cannot|never|lack|(?:do|have|wo|would|ca|could|are|did)n t))\b|"
    r"\b(?:are|am) (?:you|i) an? (?:non|un)\b|\bneither (?:i|you)\b|"
    r"\b(?:i m|you re) (?:not|unable|unwilling|ineligible|unauthori[sz]ed)\b|"
    rf"\b(?:certify|confirm|attest|affirm|declare|represent|state|agree) you {_AUXILIARY} (?:not|never|unable)\b")
# ... or by what it asks about: something in the way, whose Yes says they can't ("Would you have any objection to
# relocating?", "Is there anything that would prevent you from ...?"). An agreement that would is that rule's question
_IN_THE_WAY = re.compile(
    r"\b(?:anything|something|reasons?|circumstances?|commitments?|obligations?|restrictions?)\b.{0,60}?"
    r"\b(?:prevent|keep|stop|prohibit|preclud|barr?|limit|hinder|interfer)(?:e|s|es|ed|ing)?\b|"
    r"(?<!without )\b(?:any|an?) (?:\w+ )?(?:objections?|problems?|issues?|difficult(?:y|ies)|trouble|concerns?|"
    r"hesitations?|reservations?)\b"
    r"(?= (?:to|with|about|for|in|if|working|travell?ing|relocating|meeting|performing|lifting|standing)\b)|"
    r"\b(?:you|i) (?:\w+ )?(?:opposed|averse|against|object) ")
_READS_WHATS_IN_THE_WAY = {"restrictive_agreement"}
# About the authorization's own end or terms, which a Yes to having one doesn't say ("Will your work authorization
# expire ...?", "Is your work authorization dependent on a spouse's visa?")
_AUTHORIZATIONS_TERMS = re.compile(
    rf"^{_AUXILIARY} (?:your|the) .{{0,40}}?\b(?:authori[sz]ation|right to work|permit|visa|eligibility)\b.*"
    r"\b(?:depend\w*|expir\w*|limited|temporary|end|ends|conditional|restricted|sponsored)\b")
_READS_ITS_NOT = {"no_sponsorship", "over_younger", "under_younger", "how_heard", "alien"}
# ("Are you not authorized to work ... without sponsorship?" has two: the no_sponsorship rule reads the second)
_TWICE_TURNED = re.compile(r"(?:\b(?:not|never|unable|ineligible|unauthori[sz]ed)|n t (?:you|i))\b"
                           r"(?:(?!\brequir|\bneed).){0,80}\b(?:without|no)\b")


def _not_theirs_to_say(name: str, label: str, self_identification: bool = False) -> bool:
    """Is a question a rule's words match (`label`, normalised) one the profile's answer isn't for: about someone else
    (_ANOTHERS_QUESTION), about an authorization's end (_AUTHORIZATIONS_TERMS), or turned round (_IN_THE_WAY,
    _NOT_IN_IT)? The person's, whatever the rule. Never a self-identification question, whose words may hold its own
    choices or terms ("I am not a protected veteran", "a person who has ..."): _FAMILY reads whose that is."""
    if self_identification:
        return False
    if name not in _ABOUT_OTHERS and _ANOTHERS_QUESTION.search(label) or _AUTHORIZATIONS_TERMS.search(label):
        return True
    return (_IN_THE_WAY.search(label) is not None and name not in _READS_WHATS_IN_THE_WAY
            or _NOT_IN_IT.search(label) is not None
            and (name not in _READS_ITS_NOT or name == "no_sponsorship" and _TWICE_TURNED.search(label) is not None))


def _a_list_of_degrees(label: str, field: dict) -> bool:
    """A list labelled "Education" and no more, whose choices are degrees (Knight-Swift's): the highest degree asked."""
    return label == "education" and not another_persons(field.get("section")) \
        and not _OF_THE_FAMILY.search(norm(field.get("section"))) \
        and field.get("kind") in ("select", "listbox", "combobox") \
        and sum(degree_key(str(o)) is not None for o in field.get("options") or []) >= 2


def _rule_answer(field: dict, prof: Profile, job: dict, kind: str, asked: str, raw_label: str, label: str,
                 someone_else: re.Match[str] | bool | None) -> tuple[bool, Answer | None]:
    """The answer of the first of RULES that takes the question (`asked`: its label or name; `raw_label`: that without
    its notes; `label`: that normalised; `someone_else`: a match where it's about another person), as (False, the
    answer), or (False, None) where none takes it; (True, None) where one takes it and leaves it unanswered: another
    country's question, someone else's need, or one the profile has no answer to."""
    # a self-identification question is its own topic's, whatever else its notice's words match
    own = _self_identification(label, field)
    asked_as = "" if own else _citizen_question(asked)
    plain_email = _plain_email_box(asked, field.get("section"), kind)
    for name, pattern, getter, max_len, kinds in ([own] if own else RULES):
        if name == "email" and plain_email:
            # (a bare "Email Address" with a note that it's to be the person's alone: past the length limit and the
            # note's words; its name and its note are _plain_email_box's to read)
            value = getter(prof, job)
            return (True, None) if value in (None, "") else (False, Answer(value, name))
        if someone_else and (name in _CONTACT_RULES or name == "employee_id"):
            continue  # a reference's or an emergency contact's name, phone or email; a referrer's ID
        if name == "how_heard" and _not_how_heard_here(pattern == HOW_HEARD_LIST, label, kind,
                                                        norm(field.get("section"))):
            if pattern == HOW_HEARD and re.search(pattern, label):
                return True, None  # (asked how they heard, and a person too: theirs, never another rule's answer)
            continue  # (a referrer's or a recruiter's details, beside how the person heard)
        if name in _EEO_RULES and _FAMILY.search(label):
            continue  # "Are you the spouse of a veteran?", "Gender of your spouse": not the person's own
        if max_len is not None and len(label) > max_len:
            continue
        if kinds is not None and kind not in kinds:
            continue
        if own or re.search(pattern, label) or name == "degree" and _a_list_of_degrees(label, field):
            if name not in _CONTACT_RULES and _not_theirs_to_say(name, label, bool(own) or name in _EEO_RULES):
                return True, None  # (someone else's, or its Yes would say the opposite)
            if name == "signature" and (_named_for_another(raw_label) or _SIGNS_TOO.search(
                    norm(field.get("section"))) and another_persons(field.get("section"))
                    and not re.search(r"\b(?:your|applicant|candidate)\b", label)):
                return True, None  # (a parent's, a witness's: never the person's name)
            if pattern == _DEVICE_TYPE and not _phones_to_choose_from(field):
                continue  # a choice of other devices: not the phone's kind
            if name in _WORK_RULES and (_OTHER_COUNTRIES.search(label) or _OTHER_THAN.search(label)):
                return True, None  # another country's question: the profile's facts are the United States'
            if asked_as and name not in _ASKED_BY[asked_as]:
                continue  # the U.S. citizen's or person's question: only its own rules read it, whatever's around it
            if name == "citizen_or_authorized" and norm(raw_label) != norm(asked):
                return True, None  # (a note read out of it may change what a Yes says: "If on a visa, select No")
            if name == "us_person" and prof.get("work_authorization.us_citizen") is True:
                asked = _NOT_FOR_A_CITIZEN.sub("", asked)
            if name == "us_person" and (asked_as != "us_person" or _asks_more_than_citizenship(asked, persons=True)):
                continue  # more than the U.S. person's question asked, or a wording the check doesn't know: theirs
            if name == "us_person" and not _NAMES_RESIDENTS.search(_undotted(_from_the_question(asked))):
                getter = _among_the_named  # (a list that leaves out the permanent residents)
            if name in {"sponsorship", "no_sponsorship"} and (
                    _THEIR_FAMILY_SPONSORSHIP.search(label)
                    or _EMPLOYER_SPONSORSHIP.search(label) and not _YOUR_NEED.search(label)):
                return True, None  # someone else's need, or the employer's policy: not the person's
            # (as the form gives it, its notes too: "(Note: green card holders should select Yes.)")
            if name in {"us_citizen", "citizenship"} and _asks_more_than_citizenship(asked) \
                    and not (name == "citizenship" and re.search(r"citizenship|country of citizen|which country",
                                                                 label)):
                continue  # more than citizenship asked: the next rule's (the country, where it's asked), or theirs
            if name == "major" and someone_else and kind == "textarea" or name == "relatives_named" \
                    and re.search(r"\b(?:referen\w*|emergency|spouse)\b", _section_words(field.get("section"))):
                return True, None  # (someone else's, under a section of theirs)
            if name == "phone" and _other_kind_of_phone(label, prof):
                return True, None  # a Work Phone for a mobile: the profile's number isn't that kind's
            if name == "signature" and (_SIGNING_DATE_NAMED.search(label) or _DATE_TO_ENTER.search(raw_label)):
                return True, None  # the signing date's box, or one for a date to enter: never the name
            if name in _PLAIN_ONLY and (norm(raw_label) != norm(asked) or name != "transportation"
                                        and (_NOT_THIS_JOB.search(norm(field.get("section")))
                                             or anothers_section(field.get("section"))
                                             or name == "hours_per_week"
                                             and _OTHER_HOURS.search(_section_words(field.get("section"))))):
                # (a note read out of it may change the question; another job's or a school's block, or another
                # person's: an emergency contact's or a reference's, the review of Dec 19)
                return True, None
            value = getter(prof, job, raw_label) if _reads_question(getter) else getter(prof, job)  # type: ignore[call-arg]  # these take the question too
            if value is _NOT_ASKED:
                continue  # (its words, but another question: the next rule's)
            if name in _ONE_NUMBER and value and (field.get("numeric") or field.get("input_type") == "number"):
                value = _one_number(value, name)  # (a number box: the figure alone, or asked)
            if value is None or value == "":
                return True, None  # recognised but the profile has no answer
            return False, Answer(value, name)
    return False, None


def _fits_box(ans: Answer, kind: str, label: str) -> bool:
    """Whether the box takes the answer (`label`: its own, normalised): a text area only the person's own words (the
    common questions'), a link, pay, a start date, a status, and a yes or no or a home asked as a question."""
    # (a yes/no question drawn as a text area, as Nikon's UKG Pro draws its work-authorization questions, live run
    # 14, Oct 2026: the profile's plain Yes or No)
    # ("Is sponsorship required...?" too, unless it asks for an explanation: "If yes, please explain.")
    yes_no_box = ans.rule in {"authorized", "sponsorship", "no_sponsorship"} and polarity(ans.value) is not None \
        and bool(re.match(r"(are|do|will|would|can|have|is) you\b", label)
                 or re.match(r"is (visa |employment )?sponsorship\b", label) and not _EXPLAIN.search(label)
                 and not re.search(r"\b(specify|which|what (type|kind))\b", label))
    # (and where a person lives, asked as a question in a text area: GCU's "In what city do you live?", the full run
    # of Oct 12)
    home_box = ans.rule in {"city", "home_state"} and bool(re.match(
        r"(in )?(what|which) (city|state) do you(?!.*\b(and|why|explain|describe|tell)\b)", label))
    if (kind == "textarea" and not ans.rule.startswith("answers[")
            and ans.rule not in {"linkedin", "salary", "start_date", "auth_status"}
            and not (ans.rule == "major" and re.search(_YOUR_MAJOR, label)) and ans.rule != "relatives_named"
            and not yes_no_box and not home_box):
        return False
    return True


def _choose_from_options(field: dict, prof: Profile, job: dict, ans: Answer, kind: str, label: str, section: str,
                         unmatched: list[Answer] | None) -> Answer | None:
    """The answer as one of the field's choices, where it has them (`label` and `section`: its own, normalised); a
    choice none of them is goes to `unmatched` for a self-identification question, so it can be said."""
    options = field.get("options")
    if ans.rule == "citizen_status" and options:
        # the one choice that says U.S. citizen ("US Citizen", "Citizen of the United States"), not "Non-US Citizen"
        citizen = [o for o in options
                   if re.search(r"\b(u s|us|united states|american)\b.*\bcitizen|\bcitizen\b.*\b(u s|us|"
                                r"united states|usa)\b", norm(o))
                   and not re.search(r"\bnon\b|\bnot\b", norm(o))]
        return Answer(citizen[0], ans.rule) if len(citizen) == 1 else None
    if ans.rule == "citizenship" and options:
        # only the country itself (its name, in any of its spellings) or a plain citizen's choice of that country: never
        # one the country's words merely match ("Permanent Resident of the United States", "United States (LPR)",
        # "United States Minor Outlying Islands" for a U.S. citizen): theirs to choose
        named = choose_option(ans.value, options)
        if named is not None and not (same_country(named, ans.value) or _citizen_leaf(named, str(ans.value))):
            return None
    if ans.rule == "has_degree":
        # a plain "Yes" or "No" among the choices shown: never "No, but I have equivalent experience" or
        # "No, but I'm enrolled", which say more than the profile does; nor where the section allows an equivalent
        plain = next((o for o in options or [] if norm(o) == norm(ans.value)), None)
        if plain is None or "equivalen" in section:
            return None
        return Answer(plain, ans.rule)
    if ans.rule == "previous_employee" and ans.value == "Yes" and not options \
            and kind in {"select", "radio_group", "listbox", "checkbox_group", "combobox"}:
        return None  # (a placement's Yes, and its choices not read yet: the menu's may say more, as below)
    if kind in {"select", "radio_group", "listbox", "checkbox_group", "combobox"} and options:
        # a place lookup's entries: the one in the rest of the profile's address ("Chandler,
        # Maricopa, AZ", not "Chandler, Henderson, TX" listed before it)
        if ans.rule == "current_location":
            # among countries (Axon's "Where are you currently located?"), the profile's own; a list
            # of offices or regions is the person's to choose from
            us = [o for o in options if _US.fullmatch(norm(o))]
            home = _US.fullmatch(norm(prof.get("personal.address.country") or ""))
            return Answer(us[0], ans.rule) if home and len(us) == 1 else None
        chosen = (ans.rule in _PLACE_RULES and choose_place(ans.value, options, place_words(ans.rule, prof))
                  or choose_option(ans.value, options, names=is_name_rule(ans.rule),
                                   major=degree_major(ans.rule, prof)))
        if chosen is None and is_how_heard(ans.rule, label):
            chosen = _own_website(ans.value, options, job) \
                or picked_before(heard_wordings(prof, str(field.get("label") or ""), job), options, job,
                                 _general_heard(prof))
        if ans.rule == "previous_employee" and ans.value == "Yes" and (
                norm(chosen or "") != "yes" or sum(norm(o).split()[:1] == ["yes"] for o in options) > 1):
            return None  # (a placement's Yes: never a choice that says more, "Yes, as a former employee", nor the
            # plain one beside "Yes, as a contractor")
        if chosen is None and ans.rule == "previous_employee" and ans.value == "No":
            chosen = _neither(options)
        if ans.rule == "us_service" and chosen is not None and _fact(prof, "background.military") is True \
                and re.fullmatch(r"no (?:(?:prior|previous|u s) )?military service", norm(chosen)):
            return None  # (one who served in another country's forces picks the kind of service themselves: TJX's list)
        if chosen is None and ans.rule == "start_date":
            chosen = _same_wait(ans.value, [o for o in options if not _another_start(ans.value, o)])
        # a search prompt lists only its top level, and a full page of a paged list (Qorvo's
        # countries stop at Iran) only its start: the fill searches them for the answer. A
        # shorter paged list is all there is, so a search can't find anything else in it.
        # A long list of places (Oracle's City on Mayo Clinic's form opened at "Aaron, Clinton, KY",
        # its search flag unset) is a slice of them too: the fill searches it
        searched = (field.get("search") or field.get("paged") and len(options) >= PAGED_LIST_PAGE
                    or ans.rule in _PLACE_RULES and len(options) > PLACE_LIST_SLICE)
        # but a self-identification list is short and all there on opening, in the site's own
        # words: typing the profile's ("Decline to self-identify" into onsemi's Gender, whose
        # Oracle list is Female and Male) finds nothing and fails
        if chosen is None and searched and ans.rule not in _EEO_RULES and not isinstance(ans.value, (list, dict)):
            return ans
        if chosen is None:
            if ans.rule in _EEO_RULES and unmatched is not None:
                unmatched.append(ans)  # the profile answers it, but none of the choices is its answer
            return None
        return Answer(chosen, ans.rule)
    if kind == "combobox" and ans.rule in _NEEDS_OPTIONS:
        return None  # an attestation we won't answer without seeing the exact choices
    return ans


# Questions whose label may not say what they ask, though their choices do
_OPTION_TOPICS = ("veteran", "disability")
# A label that only says how to answer, pointing at the choices ("Please check one of the
# boxes below:"): a question that names its subject ("Do you require an accommodation?") is
# never read from its choices, even when they mention a disability, nor is a box with no
# question of its own ("", "Select an option"), whose question the page may show elsewhere
_INSTRUCTION_ONLY = re.compile(
    r"^(?:please )?(?:check|select|choose|tick|mark|pick)(?: (?:one|any|all|only|of|the|a|an|following|box|"
    r"boxes|option|options|answer|answers|response|below|that|which|apply|applies|appropriate))*$")
_POINTS_AT_CHOICES = re.compile(r"\b(?:box|boxes|below|following)\b")


_TOPIC_WORDS = {"veteran": re.compile(r"\bveteran"), "disability": re.compile(r"\bdisabilit")}
_SELF_ID = re.compile(r"\bself ?identif")


def _self_identification(label: str, field: dict) -> tuple[str, str, Getter, int | None, set[str] | None] | None:
    """The rule of a veteran or disability self-identification question, told by its words and
    its choices together. Micron's veteran question carries the whole VEVRAA notice in its
    label, where "for more information, call ..." read as an on-call question ahead of the
    veteran one. A question about something else that mentions the topic ("Do you need an
    accommodation for a disability?") has no self-identification wording and no way to decline."""
    options = field.get("options") or []
    if field.get("kind") not in _CHOICE_KINDS or not options or _FAMILY.search(label):
        return None
    for rule in RULES:
        name, pattern = rule[0], rule[1]
        if name in _OPTION_TOPICS and _TOPIC_WORDS[name].search(label) \
                and sum(bool(re.search(pattern, norm(o))) for o in options) >= 2 \
                and (_SELF_ID.search(label) or any(is_decline(o) for o in options)):
            return rule
    return None


def _only_protected_veteran(field: dict) -> bool:
    """Is this a one-choice list of exactly the protected veteran self-identification's three: "I am not a protected
    veteran", one other that names protected veterans, and one that only declines? Its label may then say no more than
    "Please select" (EMD's, Rogers', the run of Dec 27)."""
    said = [o for o in field.get("options") or [] if not is_empty_value(o)]
    if field.get("kind") not in {"select", "listbox", "combobox", "radio_group"} or len(said) != 3:
        return False
    named = [o for o in said if re.search(r"\bprotected veterans?\b", norm(o)) and not is_decline(o)]
    return len(named) == 2 and any(_only_declines(o) for o in said if o not in named) \
        and sum(bool(re.fullmatch(r"(?:no )?i am not a protected veteran", norm(o))) for o in named) == 1


def _topic_from_options(options: list[str], prof: Profile, job: dict) -> Answer | None:
    """"Please check one of the boxes below:" on Workday's disability form: its choices ("Yes,
    I have a disability…", "No, I do not have a disability…") say what it asks."""
    for name, pattern, getter, _, _ in RULES:
        if name in _OPTION_TOPICS and sum(bool(re.search(pattern, norm(o))) for o in options) >= 2:
            return Answer(getter(prof, job), name)
    return None


_PLACE_RULES = {"address1", "postal", "city", "state", "home_state", "county"}

# Arizona's cities by county, for a form's County (Oracle's address block requires one) when the
# profile names its city but not its county. A city split between counties counts where most of
# it is (Peoria and Queen Creek in Maricopa, Apache Junction in Pinal); one split evenly (Sedona)
# isn't listed, and the person is asked.
_AZ_COUNTIES = {
    "Maricopa": {"phoenix", "chandler", "tempe", "mesa", "scottsdale", "gilbert", "glendale", "peoria", "goodyear",
                 "surprise", "avondale", "buckeye", "tolleson", "laveen", "cave creek", "carefree", "fountain hills",
                 "el mirage", "litchfield park", "sun city", "sun city west", "paradise valley", "anthem",
                 "ahwatukee", "youngtown", "waddell", "new river", "queen creek", "sun lakes", "wickenburg"},
    "Pinal": {"san tan valley", "casa grande", "maricopa", "apache junction", "gold canyon", "florence", "coolidge",
              "eloy"},
    "Pima": {"tucson", "oro valley", "marana", "sahuarita", "vail", "green valley"},
    "Yavapai": {"prescott", "prescott valley", "cottonwood", "chino valley", "camp verde"},
    "Coconino": {"flagstaff", "page", "williams"},
    "Yuma": {"yuma", "san luis", "somerton"},
    "Mohave": {"lake havasu city", "kingman", "bullhead city"},
    "Cochise": {"sierra vista", "douglas", "bisbee", "benson"},
}


def county_of(prof: Profile) -> str | None:
    """The profile's county, or for an Arizona address the county its city is in."""
    named = str(prof.get("personal.address.county") or "").strip()
    if named:
        return named
    if norm(prof.get("personal.address.state")) not in ("az", "arizona"):
        return None
    return _az_county(norm(prof.get("personal.address.city")))


# Metro areas by county: Phoenix's takes in Pinal County's towns (San Tan Valley, Maricopa)
_SAME_METRO = {"Pinal": "Maricopa"}
_ICIMS_PLACE = re.compile(r"^\s*usa?\s*-\s*([a-z]{2})\s*-\s*(.+)$", re.I)  # "US-AZ-Chandler"


def _az_county(city: str) -> str | None:
    return next((county for county, cities in _AZ_COUNTIES.items() if city in cities), None)


def _az_metro(city: str) -> str | None:
    county = _az_county(city)
    return _SAME_METRO.get(county, county) if county else None


def lives_near(prof: Profile, location: str) -> bool:
    """Whether an Arizona profile's city is in the metro area of a place the job names:
    "Tempe, AZ" or "Phoenix, Arizona, United States" for Chandler, not "Tucson, AZ"."""
    if norm(prof.get("personal.address.state")) not in ("az", "arizona"):
        return False
    home = _az_metro(norm(prof.get("personal.address.city")))
    if home is None:
        return False
    for place in re.split(r"[;|/\n]| or ", location):
        if m := _ICIMS_PLACE.match(place):
            state, town = m.group(1), m.group(2)
        else:
            town, _, rest = place.partition(",")
            state = (norm(rest).split() or [""])[0]
        if norm(state) in ("az", "arizona") and _az_metro(norm(town)) == home:
            return True
    return False


def place_words(rule: str, prof: Profile) -> list[str]:
    """For an address field: the rest of the profile's address, which tells apart the entries
    of a place lookup (Oracle's City lists "Chandler, Henderson, TX" before "Chandler,
    Maricopa, AZ"). Empty for any other field."""
    if rule not in _PLACE_RULES:
        return []
    words = [prof.get("personal.address.city"), prof.get("personal.address.postal_code"), county_of(prof)]
    state = str(prof.get("personal.address.state") or "").strip()
    if state.upper() in US_STATES:
        words += [state.upper(), US_STATES[state.upper()]]
    elif state:
        words += [state, *(code for code, name in US_STATES.items() if norm(name) == norm(state))]
    return [str(w) for w in words if w]


# A street as address lookups list it: "1234 East Some Road" is their "1234 E SOME RD"
_STREET_WORDS = {"north": "n", "south": "s", "east": "e", "west": "w", "northeast": "ne", "northwest": "nw",
                 "southeast": "se", "southwest": "sw", "street": "st", "road": "rd", "avenue": "ave", "drive": "dr",
                 "lane": "ln", "boulevard": "blvd", "court": "ct", "place": "pl", "parkway": "pkwy", "circle": "cir",
                 "highway": "hwy", "terrace": "ter", "trail": "trl", "apartment": "apt", "suite": "ste"}


def _place_part(s: Any) -> str:
    return " ".join(_STREET_WORDS.get(w, w) for w in norm(s).split())


def choose_place(value: Any, options: list[str], near: list[str]) -> str | None:
    """A place lookup's entry ("Chandler, Maricopa, AZ"; "85225, Chandler, Maricopa, AZ"): of
    those whose first part is the value (not "Chandler Heights, …"; a street matches with
    its words abbreviated, "1234 East Some Road" ~ "1234 E SOME RD"), the one naming most of
    the rest of the address. None when no entry starts with the value."""
    v = _place_part(value)
    first = [o for o in options if v and _place_part(o.split(",")[0]) == v]
    if not first:
        return None
    words = {norm(w) for w in near} - {"", v}
    # whole parts only: "Chandler Heights" is not "Chandler"
    return max(first, key=lambda o: len({norm(part) for part in o.split(",")} & words))  # the first, on a tie


def is_name_rule(rule: str) -> bool:
    """Answers that are names (a school, an employer), matched by name only."""
    return bool(re.search(r"\.(school|company|employer)$|^(school|current_company)$", rule or ""))


def is_eeo_rule(rule: str) -> bool:
    """Self-identification answers (gender, race, veteran, disability, ...): one of the list's
    own choices, picked from it, never typed in to search for it."""
    return rule in _EEO_RULES


_WEBSITE = re.compile(r"\b(web ?site|careers? (site|page|portal)|company site)\b", re.I)


_OWN_SITE = re.compile(r"(?:company|corporate|employer) (?:(?:web ?site|site|page)|careers (?:site|page))")


_US = re.compile(r"(the )?(united states( of america)?|usa?)")
_WAIT = re.compile(r"\b(\d+|one|two|three|four|six|eight)[ -]?(day|week|month)s?\b")
_WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "six": 6, "eight": 8}


def _days(text: Any) -> int | None:
    """How long a start takes, in days: "Immediately" 0, "2 weeks after offer" 14, "30 Days" 30."""
    n = norm(text)
    if re.search(r"\b(immediate(ly)?|asap|right away)\b", n):
        return 0
    if len(re.findall(r"\d+", n)) > 1 or re.search(r"\b(to|or|between)\b", n):
        return None  # a range ("2-4 Weeks", "1 to 3 months"): not one wait
    m = _WAIT.search(n)
    if not m:
        return None
    count = int(m.group(1)) if m.group(1).isdigit() else _WORD_NUMBERS[m.group(1)]
    return count * {"day": 1, "week": 7, "month": 30}[m.group(2)]


def _same_wait(value: Any, options: list[str]) -> str | None:
    """The choice for the same start as the profile's earliest one, however each is worded
    ("2 weeks after offer" is Insight's "2 Week Notice"; a month is "30 Days"). Never a sooner
    or later one."""
    want = _days(value)
    if want is None:
        return None
    same = [o for o in options if (d := _days(o)) is not None and abs(d - want) <= 3]
    return same[0] if len(same) == 1 else None


def said_alike(a: str, b: str) -> bool:
    """The same words, whatever their capitals, spaces and punctuation ("AcmeMarket.com", "Acme Market.com")."""
    one, other = (re.sub(r"[^a-z0-9]", "", str(x).lower()) for x in (a, b))
    return bool(one) and one == other


def picked_before(wordings: list[str], options: list[str], job: dict, general: str) -> str | None:
    """The choice that is one the person picked before, word for word; a pick that is an own-site answer ("Company
    Website"), where the general answer is one too, is the employer's own site in this list's words."""
    for said in wordings:
        same = [o for o in options if said_alike(o, said)]
        if len(same) == 1:
            return same[0]
        company = job.get("company")
        if is_own_site(general) and is_own_site(said, company) \
                and (own := _own_website("Company website", options, job)) is not None:
            return own
    return None


def _neither(options: list[str]) -> str | None:
    """Dutch Bros' "Neither.", the one choice beside exactly "I currently work ..." and "I previously worked ...": the
    No of "Do you currently or have you previously worked for us?"."""
    real = [o for o in options if not is_empty_value(o)]
    none = [o for o in real if norm(o) == "neither"]
    matched = (re.match(r"i (currently work|previously worked) (?:for|at) ", norm(o)) for o in real)
    said = sorted(m.group(1) for m in matched if m)
    return none[0] if len(real) == 3 and len(none) == 1 and said == ["currently work", "previously worked"] else None


# (a website that is someone else's, however it's worded: another source's, a group's the employer doesn't own, or the
# person's own site)
_NOT_THEIR_SITE = re.compile(r"\b(?:indeed|linkedin|glassdoor|monster|ziprecruiter|handshake|university|college|school|"
                             r"other|agency|recruiter|referral|personal|portfolio|association|network|society|chamber|"
                             r"industry|professional|alumni|affiliate|partner|trade|chapter|union|conference|"
                             r"community|military)\b", re.I)
# The words of a website's name that are nobody's ("Corporate Website", "Careers Site"): any other word names someone
_SITE_WORDS = {"company", "corporate", "employer", "our", "the", "career", "careers", "web", "website",
               "site", "page", "portal", "job", "jobs", "opportunities", "opportunity", "direct", "external",
               "official", "home", "homepage", "online", "s", "on", "from", "or", "posting", "listing", "search",
               "board", "com"}
# (these are a job board's words too: the employer's own only beside one of the words that say so)
_BOARD_WORDS = {"job", "jobs", "search", "board", "posting", "listing"}
_THEIRS_SAID = {"company", "corporate", "employer", "our"}
_SITE_NOUNS = {"web", "website", "site", "page", "portal", "homepage", "career", "careers"}


def _whole_names(company: Any) -> list[str]:
    """An employer's whole name as it may be written: in full, without "The" and the words that only say it's a company,
    the short names its entry on the lists gives it, and its initials (3 or more). Never one word of it."""
    full = re.sub(r"^the ", "", norm(company))
    bare = re.sub(r"(?: (?:inc|incorporated|corp|corporation|co|company|llc|ltd|plc))+$", "", full)
    initials = "".join(w[0] for w in bare.split() if w not in {"of", "and", "the"})
    return [n for n in dict.fromkeys([full, bare, *(norm(a) for a in employer_aliases(str(company or ""))),
                                      initials if len(initials) > 2 else ""]) if n]


def is_own_site(text: Any, company: Any = None) -> bool:
    """Is a choice or an answer exactly the employer's own website: site words alone ("Company Website", "Careers
    Site"), or the whole name of the employer given (or "[employer]") and site words ("Acme Careers",
    "Acme.com/careers"), with nothing else left over?"""
    said = re.sub(r"^(?:https?://)?(?:www\.)?(?:the )?", "", str(text or "").strip().lower())
    said = said.replace("'s ", " ").replace("\u2019s ", " ")
    named = False
    for name in sorted([_EMPLOYER, *_whole_names(company)], key=len, reverse=True):
        spelled = r"[\W_]*".join(re.escape(w) for w in name.split())
        said, n = re.subn(rf"(?<![a-z0-9]){spelled}", " ", said, count=1)
        if n:
            named = True
            break
    words = set(re.findall(r"[^\W_]+", said))
    if re.search(r"(?<![a-z0-9])web(?![a-z0-9])(?![\W_]*(?:site|page|portal))", said):
        return False  # ("Web" alone, "Online / Web": the internet, not the employer's site)
    if not words <= _SITE_WORDS or words & _BOARD_WORDS and not words & _THEIRS_SAID:
        return False
    # (a bare "Homepage" is nobody's own: whose home page isn't said)
    return bool(words & (_SITE_NOUNS | {"com"}) if named else words & _SITE_NOUNS - {"homepage"}
                and not words & {"home", "homepage"})


def _own_website(value: Any, options: list[str], job: dict) -> str | None:
    """"Company Website" (how the person heard of the job) is the employer's own site, which
    a form may call "ONTO Website", "Careers Site", "Acme Careers" or "Acme.com". Never another's: where two choices
    may be it, neither."""
    if not re.search(r"\b(company|employer|career|careers|corporate)\b.*\b(web ?site|site|page)\b", str(value), re.I):
        return None
    names = _whole_names(job.get("company"))
    # one that names the employer, over one whose words name nobody
    sites = [o for o in options if is_own_site(o, job.get("company")) and not is_own_site(o)
             and not {"home", "homepage"} & set(norm(o).split())]
    if not sites:
        # ("Linde homepage": the employer's name and "homepage")
        sites = [o for o in options if any(re.fullmatch(rf"(?:the )?{re.escape(n)}(?: s)? home ?page", norm(o))
                                           for n in names if n not in _EVERYDAY_NAMES)]
    if not sites:
        nobodys = [o for o in options if is_own_site(o)]
        # (one that says no more than the employer's own, beside another's website; else only where no other is)
        others = [o for o in options if o not in nobodys and _WEBSITE.search(o)]
        sites = [o for o in nobodys if _OWN_SITE.fullmatch(norm(o))] or ([] if others else nobodys)
    if not sites:
        # ("EMS Website" for Example Market Stores: its initials and website words, where they can be no other site's)
        bare = re.sub(r"(?: (?:inc|incorporated|corp|corporation|co|company|llc|ltd|plc))+$", "",
                      re.sub(r"^the ", "", norm(job.get("company"))))
        initials = "".join(w[0] for w in bare.split() if w not in {"of", "and", "the"})
        if len(initials) >= 3 and initials not in _NOT_INITIALS:
            sites = [o for o in options
                     if re.fullmatch(rf"(?:the )?{initials} (?:web ?site|careers? (?:site|page|web ?site))", norm(o))]
    if not sites:  # no website among them, but the employer itself (ASML's "ASML", nightly live check Oct 11)
        # (its whole name, never a word of it: "Texas" isn't Texas Instruments)
        sites = [o for o in options if norm(o) in names]
    return sites[0] if len(sites) == 1 else None


# Three letters that are a job board's short form or a word too: never read as an employer's initials (and two letters
# are never read so: "LI", "CB", "ZR" and "GD" are job boards, "IN" a word)
_NOT_INITIALS = {"zip", "job", "web", "gov", "usa"}


# Employers' first words that are everyday or places' words too: an answer that has one doesn't name the employer
# ("No, I've never applied" at Applied Materials; "Phoenix, Arizona" at Phoenix Children's)
_EVERYDAY_NAMES = {"applied", "phoenix", "arizona", "texas", "american", "national", "global", "united", "general",
                   "first", "advanced", "early", "blue", "capital", "bank", "state", "city", "county", "university",
                   "college", "health", "banner", "western", "southern", "northern", "eastern", "central", "pacific",
                   "digital", "public", "home", "valley", "desert", "mountain", "sun", "salt", "river"}

# What doesn't make an employer's name its own ("The Boeing Company", "Acme Technologies Inc")
_NAME_FILLER = {"the", "inc", "incorporated", "corp", "corporation", "co", "company", "group", "llc", "ltd", "plc",
                "technologies", "technology", "holdings", "international", "and"}


def is_how_heard(rule: str, label: str) -> bool:
    """The question of how the person heard of the job, answered from the profile or from an answer they
    remembered for it (a list's: its source by its name too)."""
    return rule == "how_heard" or rule.startswith("answers[") and _asks_how_heard(label, listed=True)


def _asks_how_heard(label: str, listed: bool) -> bool:
    """Do a box's words ask how the person heard of the job (HOW_HEARD; and a list's, HOW_HEARD_LIST)?"""
    said = norm(clean_label(_without_notes(label)))
    return bool(re.search(HOW_HEARD, said) or listed and re.search(HOW_HEARD_LIST, said))


_EMPLOYER = "[employer]"  # (in a remembered how-heard pick: the name of the employer asking)
# A pick that says something of one application (who referred them, that they worked there, an event they were at):
# never taken to another list
_ONE_APPLICATION = re.compile(r"\b(?:refer\w*|employee|former|previous|current|recruit\w*|contacted|rehire|associate|"
                              r"team ?member|friend|family|agency|fair|event)\b", re.I)


def _for_any_employer(answer: str, company: str) -> str | None:
    """A pick that is the employer's whole name, alone or with its site's words ("Acme Careers", "Acme.com/careers"),
    with "[employer]" for the name; None for any other."""
    if not (is_own_site(answer, company) and not is_own_site(answer) or norm(answer) in _whole_names(company)):
        return None
    for name in sorted(_whole_names(company), key=len, reverse=True):
        spelled = r"[\W_]*".join(re.escape(w) for w in name.split())
        said, n = re.subn(rf"(?i)(?<![a-z0-9]){spelled}", _EMPLOYER, answer, count=1)
        if n:
            return said
    return None


def _for_employer(answer: Any, job: dict | None) -> Any | None:
    """A remembered answer with this job's employer where it says "[employer]"; None where the job names none."""
    if not isinstance(answer, str) or _EMPLOYER not in answer:
        return answer
    company = re.sub(r"\s*\([^)]*\)", "", str((job or {}).get("company") or "")).strip()
    return answer.replace(_EMPLOYER, company) if company else None


def _heard_common(item: Any) -> bool:
    """Is a kept answer the person's own for every employer: the common question's ("How did you hear about jobs
    there?"), by its mark, or in a file without one an exact choice of it under its own pattern?"""
    if not isinstance(item, dict) or item.get("bank"):
        return isinstance(item, dict) and item.get("bank") == "heard_about"
    bank = next((q for q in config.question_bank() if q.get("id") == "heard_about"), {})
    if item.get("match") == bank.get("match") and item.get("answer") in (bank.get("choices") or []):
        return True
    return _hand_written_heard(item)


def _hand_written_heard(item: dict) -> bool:
    """Did the person write this into answers.yaml by hand, for every how-heard question: no question's words, no
    employer, and a pattern question_pattern never makes? One the desk kept from a card has them."""
    match = str(item.get("match") or "")
    return not any(item.get(k) for k in ("question", "from", "at", "section", "earlier", "core", "matched")) \
        and not any(made in match for made in (r"(?:\s", r"\s+", "\\ ")) \
        and match != config.question_pattern(match) and _asks_how_heard(match, listed=True)


def _general_heard(prof: Profile) -> str:
    """The person's general answer to how they heard of a job: the profile's, else the common question's."""
    said = prof.get("preferences.how_did_you_hear") or next(
        (i.get("answer") for i in _listed(prof.get("answers"))
         if _heard_common(i) and i.get("answer")), "")
    return str(said or "")


# The sources a pick and a general answer can both be, besides the employer's own site: a board by its name alone
_HEARD_SOURCE = re.compile(r"(linkedin|linked in|indeed|glassdoor|ziprecruiter|monster|handshake)(?: ?com)?(?: jobs)?")


def _same_source(pick: str, general: str) -> bool:
    """Is a pick the same kind of source as the person's general answer: the same words, both the employer's own site,
    or both the same board? Never read from another employer's name: its site is "[employer]" or nobody's."""
    def kind(text: str) -> str | None:
        if is_own_site(text):
            return "own site"
        named = _HEARD_SOURCE.fullmatch(norm(text))
        return named.group(1).replace(" ", "") if named else None
    return said_alike(pick, general) or kind(pick) is not None and kind(pick) == kind(general)


def _heard_pick(prof: Profile, item: dict, job: dict | None) -> dict | None:
    """A how-heard answer kept from a card, as this employer may be given it: the one picked here, else another's or
    an unmarked one only where it's the same kind of source as the general answer; None to ask."""
    company = (job or {}).get("company")
    for pick in [item, *(e for e in _listed(item.get("earlier")) if isinstance(e, dict))]:
        if same_employer_as(pick.get("from"), company):
            return {**item, "answer": pick.get("answer"), "from": pick.get("from")}
    return item if _same_source(str(item.get("answer") or ""), _general_heard(prof)) else None


def _has_general_heard(prof: Profile, label: str, kind: str) -> bool:
    """Will the person's general how-heard answer (the profile's, or the common question's) answer this box?"""
    said = norm(clean_label(_without_notes(label)))
    if prof.get("preferences.how_did_you_hear") and (re.search(HOW_HEARD, said) or kind in _SOURCE_LISTS):
        return True
    for item in _listed(prof.get("answers")):
        if _heard_common(item) and item.get("answer") not in (None, ""):
            try:
                return re.search(str(item.get("match")), label, re.I) is not None
            except re.error:
                return False
    return False


def keeps_the_pick(prof: Profile, label: str, box: dict) -> bool:
    """Is a card's answer one this application must be given as picked: any how-heard one, which the general answer,
    or another employer's rules for picks, would otherwise be read instead of?"""
    return _asks_how_heard(label, listed=True)


def heard_as_saved(prof: Profile, label: str, shown: str, job: dict | None) -> bool:
    """Is what a how-did-you-hear box shows the very choice of the person's saved answer (their general one, or one
    they picked before), or the employer's own website where that's the answer? Never a choice that only holds its
    words ("Former employee referral" for "Employee referral", "LinkedIn Recruiter" for "LinkedIn")."""
    general = _general_heard(prof)
    if not general or not _asks_how_heard(label, listed=True):
        return False
    return any(norm(shown) == norm(said) for said in [general, *heard_wordings(prof, label, job)]) \
        or _own_website(general, [shown], job or {}) is not None


def heard_wordings(prof: Profile, label: str, job: dict | None) -> list[str]:
    """The choices the person picked before where asked how they heard of a job, each tried word for word: this
    employer's first; another employer's, or an unmarked one, only where it's the same kind of source as their general
    answer."""
    asked = _bare_question(label)
    company = (job or {}).get("company")
    general = _general_heard(prof)
    found = []
    for item in _listed(prof.get("answers")):
        if not isinstance(item, dict) or item.get("bank") or item.get("at") or not item.get("question") \
                or anothers_section(item.get("section")) or not _asks_how_heard(str(item["question"]), listed=True):
            continue
        for pick in [item, *(e for e in _listed(item.get("earlier")) if isinstance(e, dict))]:
            kept = pick.get("answer")
            if not isinstance(kept, str) or not (said := _for_employer(kept, job)):
                continue
            here = same_employer_as(pick.get("from"), company)
            if here or _same_source(kept, general):
                found.append(((not here, _bare_question(str(item["question"])) != asked), said))
    return list(dict.fromkeys(said for _, said in sorted(found, key=lambda x: x[0])))


def heard_marks(rule: str, label: str, prof: Profile, job: dict | None) -> dict[str, Any]:
    """What a fill of a how-heard box is marked with: the employer asking, whose own site "Company website" means,
    and the choices the person picked before (Browser.fill reads both)."""
    company = str((job or {}).get("company") or "")
    if not company or not is_how_heard(rule, clean_label(label)):
        return {}
    return {"employer": company, "wordings": heard_wordings(prof, label, job), "general": _general_heard(prof)}


def answer_to_remember(label: str, answer: Any, company: str) -> Any | None:
    """What of a person's answer to keep for the questions of later applications, or None for nothing. An answer
    that names the employer it was given to ("Acme website", to how they heard of the job) isn't another's: for
    that question it's kept as "Company Website", which each form's list words as its own employer's site
    (_own_website); any other is for this application only (issue #112, note 27)."""
    words = [w for w in norm(company).split() if w not in _NAME_FILLER]
    if not words:
        return answer
    if _asks_how_heard(label, listed=True) and not _WEBSITE.search(str(answer)) \
            and (theirs := _for_any_employer(str(answer), company)) is not None:
        return theirs
    # its first word, or (where that's an everyday or a place's word: "Applied", "Phoenix") its whole name
    said = norm(answer).split()
    if words[0] in _EVERYDAY_NAMES:
        joined = " ".join(said)
        if not re.search(rf"\b{re.escape(' '.join(words))}\b", joined):
            return answer
    elif words[0] not in said:
        return answer
    if _asks_how_heard(label, listed=True) and _WEBSITE.search(str(answer)):
        return "Company Website"
    return None


# not "Institution that issued your license": a licence's or certificate's, not a school's
_EDU_START = re.compile(r"^(school|university|college|institution)\b(?!.*\b(licen[cs]\w*|certif\w*))")
_EDU_FIELD = re.compile(r"^(school|university|college|institution|degree|discipline|major|field of study)\b"
                        r"(?!.*\b(licen[cs]\w*|certif\w*))")
# (not "Position Applied For", the job being applied to)
_JOB_FIELD = re.compile(r"^(company|employer|job title|title|position)\b(?! (applied|"
                        r"you are applying|of interest|desired|sought))")
_DATE_PART = re.compile(r"^(start|end|from|to)( date)?( (year|month))?$")
# The other boxes of a job's or school's block, which come between its name and its dates
_IN_BLOCK = re.compile(r"^(location|city|state|country|description|role description|responsibilit\w*|summary|"
                       r"gpa|grade|overall result|i currently|current(ly)?)\b")


_ROW_LIST = {"work": ("work_history", "Work Experience", "company"), "education": ("education_history", "Education",
                                                                                 "school")}


# Short forms of a title's words, read as the words ("Sr. Technician" is "Senior Technician")
_TITLE_SHORT = {"sr": "senior", "jr": "junior", "asst": "assistant", "assoc": "associate", "mgr": "manager",
                "supv": "supervisor", "tech": "technician", "rep": "representative", "engr": "engineer"}
# An employer that is the person themself: their name in another box of the row is their true answer
_SELF_EMPLOYED = re.compile(r"self ?employ(?:ed|ment)?|freelanc(?:e|er)|independent contractor")


def _row_title(said: Any) -> str:
    """A job title as two rows' are compared: the same words, short forms written out."""
    return " ".join(_TITLE_SHORT.get(word, word) for word in norm(said).split())


def _row_employer(name: Any) -> str:
    """An employer's (or school's) name as a row's is compared with an entry's: the whole of it (_employer_key), with
    apostrophes and hyphens dropped ("McDonalds", "Wal-Mart"), words in brackets and a closing "Stores". Never one name
    inside another: "Banner Bank" is not Banner, nor "Intel Security Services" Intel."""
    words = _employer_key(re.sub(r"\([^)]*\)|['\u2019\-]", "", str(name or ""))).split()
    while len(words) > 1 and words[-1] in ("store", "stores"):
        words = _employer_key(" ".join(words[:-1])).split()
    return "".join(words)


def _dates_differ(entry: dict, shown: dict[str, str]) -> bool:
    """Does a date a row shows say another year, or month, than the entry's?"""
    for part, value in shown.items():
        (month, year), (m, y) = month_and_year(value), month_and_year(entry_dates(entry)[part == "end"])
        if year and y and (year != y or month and m and month != m):
            return True
    return False


def _dates_agree(entry: dict, shown: dict[str, str]) -> bool:
    """Is the start (or, for one that's over, the end) a row shows the entry's?"""
    return not _dates_differ(entry, shown) and any(
        month_and_year(value)[1] and month_and_year(entry_dates(entry)[part == "end"])[1]
        for part, value in shown.items())


def _dates_deny(entry: dict, shown: dict[str, str], job: bool) -> bool:
    """Do the dates a row shows say it is another stint than the entry's: another start, another end of one that's
    over, or, on a job still held, an end with no start beside it to say which stint ended?"""
    if job and still_held(entry) and (end := shown.get("end")) and not is_present(end):
        return "start" not in shown or _dates_differ(entry, {"start": shown["start"]})
    return _dates_differ(entry, shown)


def _may_be(entry: dict, shown: dict[str, str], others: list[str]) -> bool:
    """May a row that shows no employer and no title be this entry's? Only where all else it shows (`shown`, by the
    entry's attribute; `others`, the words of its other boxes) is the entry's: its dates with nothing else said of them,
    a degree and a major where the entry has them, a town or duties in the entry's own words. One that shows anything
    else is of a job or a school whose name the site couldn't read. (A held job's end the site wrote, the day's month
    for "Present", is no sign either way: its start says it.)"""
    start, end = entry_dates(entry)
    for part, value in shown.items():
        said = norm(value)
        if part in ("start", "end"):
            year, its = month_and_year(value)[1], month_and_year(start if part == "start" else end)[1]
            held = part == "end" and still_held(entry) and (is_present(value) or "start" in shown)
            if not held and (not year or not its or _dates_differ(entry, {part: value})):
                return False
        elif part == "degree":
            if not _same_degree(value, str(entry.get("degree") or ""), str(entry.get("major") or "")):
                return False
        elif not (its_own := norm(entry.get(part))) or said not in its_own and its_own not in said:
            return False
    own = {norm(v) for v in entry.values() if isinstance(v, (str, int))}
    return all(norm(o) in own for o in others)


def _row_matches(shown: list[tuple[str, str, dict[str, str]]], entries: list[dict], name_attr: str) -> dict[int, int]:
    """Which entry each row the page shows is (row: entry), by its employer and title, never by its place. Rows with
    both are matched first, so a row with only an employer never takes another's entry, and those whose dates are the
    entry's before those that show none. A row whose title is another than the entry's is no entry's, nor one whose
    dates say another stint (_dates_deny): it would be given that entry's employer, its end taken out and "I currently
    work here" ticked. Of two stints alike with no dates shown, in the order they stand."""
    given: dict[int, int] = {}
    for both, dated in ((True, True), (True, False), (False, True), (False, False)):
        for i, (name, title, dates) in enumerate(shown):
            if i in given or bool(name and title) != both or not (name or title):
                continue
            same = [n for n, e in enumerate(entries) if n not in given.values()
                    and (not name or _row_employer(e.get(name_attr)) == _row_employer(name))
                    and (not title or _row_title(e.get("title")) == _row_title(title)
                         or bool(name) and not e.get("title"))
                    and not _dates_deny(e, dates, name_attr == "company")
                    and (not dated or _dates_agree(e, dates))]
            if len(same) == 1 or both and same:
                given[i] = same[0]
    return given


def _lettered(n: int) -> str:
    """What tells the second and later of the same apart, by a letter: "" for the first (0), then ", B", ", C"."""
    return f", {chr(ord('A') + n % 26) * (n // 26 + 1)}" if n else ""


def _row_shows(g: list[dict], kind: str) -> tuple[dict[str, str], list[str]]:
    """What a row's boxes show: by the entry's attribute (its first box for each; a date in two boxes, Month and Year,
    as one), and the words of its other text boxes. Never a list on its own first choice, nor one on "Select One"."""
    name_attr, patterns = _ROW_LIST[kind][2], _WORK_FIELDS if kind == "work" else _EDUCATION_FIELDS
    said: dict[str, str] = {}
    halves: dict[str, dict[str, str]] = {}
    others: list[str] = []
    seen: set[str | None] = set()
    for f in g:
        value = f.get("value")
        attr, part = _row_attr(f, patterns), _date_part(f)
        halved = attr in ("start", "end") and part in ("month", "year")
        whole = not halved and attr in (name_attr, "title", "start", "end", "degree", "major", "description",
                                        "location")
        first = attr not in seen
        if whole:
            seen.add(attr)
        if is_empty_value(value) or not isinstance(value, (str, int)) or isinstance(value, bool) or unset_choice(f) \
                or site_default(f):
            continue
        text = _phenoms_date(value) if attr in ("start", "end") else str(value).strip()
        if attr is not None and halved:
            halves.setdefault(attr, {}).setdefault(part, text)
        elif attr is not None and whole and first:
            said[attr] = text
        elif f.get("kind") in ("text", "textarea") and re.search(r"[^\W\d_]{3}", text):
            others.append(text)
    for attr, half in halves.items():  # (a month alone says nothing)
        if "year" in half:
            month = month_named(half.get("month"))
            said.setdefault(attr, f"{month:02d}/{half['year']}" if month else half["year"])
    return said, others


def _row_attr(f: dict, patterns: list[tuple[str, str]]) -> str | None:
    """The entry's attribute a row's box asks for, by its label, or its group's for a "Month" or "Year" in one."""
    for words in (f.get("label"), f.get("page_section", f.get("section")) if _date_part(f) else ""):
        label = norm(clean_label(words or ""))
        if (attr := next((a for pattern, a in patterns if re.search(pattern, label)), None)) is not None:
            return attr
    return None


def row_says(g: list[dict]) -> str:
    """What tells a row of a form from its others, by what it shows: its employer (or school), title and start. ""
    for one that shows neither employer nor title. (The browser knows a row the page drew again by it.)"""
    kind = str(g[0]["row"]["kind"])
    said, _ = _row_shows(g, kind)
    name, title = said.get(_ROW_LIST[kind][2], ""), said.get("title", "")
    return "\x00".join([kind, name, title, said.get("start", "")]) if name or title else ""


def still_says(was: str, now: str) -> bool:
    """Does a row still show the job or school it did (two of row_says)? One that showed nothing may be any; one that
    shows more than it did, or less, is the same; one that's empty now, or shows another employer, title or start, is
    not."""
    if not was or not now:
        return not was
    (*names, start), (*names_now, start_now) = was.split("\x00"), now.split("\x00")
    return all(not a or not b or norm(a) == norm(b) for a, b in zip(names, names_now)) and (
        same_date(start, start_now) or None in (month_and_year(start)[1], month_and_year(start_now)[1]))


def _row_names(rows: list[tuple[str, str, dict[str, str]]], bare: str, title_of: str) -> list[str]:
    """What each of these rows is called on the card, no two alike as their keys are made (norm): its employer, else
    its title, else `bare` ("Another job"); its title too where another row has that employer, then its start; and a
    letter for those that show the same."""
    said = [name or title or bare for name, title, _ in rows]
    for more in ([title if name else "" for name, title, _ in rows], [dates.get("start", "") for *_, dates in rows]):
        keys = [norm(s) for s in said]
        said = [f"{s}, {m}" if m and keys.count(k) > 1 else s for s, m, k in zip(said, more, keys)]
    out: list[str] = []
    for s in said:
        n = 0
        while norm(s + _lettered(n)) in {norm(o) for o in out}:
            n += 1
        out.append(s + _lettered(n))
    return [f"{s} ({title_of.lower()})" for s in out]


def _with_rows(fields: list[dict], prof: Profile) -> list[dict]:
    """The boxes of one of Phenom's pages, each of a job or school told whose it is: those of its rows
    (_with_page_rows), and those that stand in no row beside an employer's (_beside_employers). Any other page's are as
    they were. Safe to run again on what it gave."""
    if not any(f.get("phenom") for f in fields):
        return fields
    # (one the page numbers is left to its number)
    return _beside_employers([_in_others_row(f) if f.get("other_row") and _numbered_block(f) is None else f
                              for f in _with_page_rows(fields, prof)], prof)


def _in_others_row(f: dict) -> dict:
    """A box of a row that's no job or school of the person's (a reference's, a certificate's, or one the page doesn't
    say what of), or of one of several schools the reader couldn't tell apart as rows: asked under the words it stands
    under, for this application alone, never filled as the person's."""
    row = f["other_row"]
    return {**f, "whose": (row.get("said") or "Another entry on the form") + _lettered(int(row["n"]) - 1),
            "row_key": f"other {row['id']}"}


def _with_page_rows(fields: list[dict], prof: Profile) -> list[dict]:
    """The boxes of a form's rows for jobs and schools that carry no number of their own (the reader's `row`: Phenom's,
    live Dec 23) given the section of the profile's entry they're for ("Work Experience 2"), so the numbered rules fill
    them, dates among them. A row the site filled from the resume is that of the entry with its employer and title
    (_row_matches), never of its place; a row that shows neither takes an entry no row shows, in the profile's order,
    where nothing else it shows is another's (_may_be). A row of a job the profile doesn't have is left as it is, and
    what it asks is asked as that row's: `whose` names its employer, for the person's card alone, and its section says
    only that it's another job, as a section goes into reports, notes and logs. `row_key` is the row itself (the
    reader's id for it), which the person's answers to it are kept under: what it shows and its place change as it's
    filled, as rows come and go, and as the profile does. A row already numbered by the page is left to its number. A
    box of a row that shows the row's own employer where it asks for something else (the Venetian's resume reading put
    the company in Street Address and Job Duties), or an end date where the profile's job is still held, is read as
    empty (`echo`). Safe to run again on what it gave
    (in_rows): `page_section` keeps the page's own."""
    groups: dict[tuple[str, int], list[dict]] = {}
    for f in fields:
        row = f.get("row")
        if row:
            groups.setdefault((row["kind"], row["n"]), []).append(f)
    if not groups:
        return fields
    changed: dict[int, dict] = {}  # by the box's place in `fields`
    for kind, (key, title_of, name_attr) in _ROW_LIST.items():
        rows = [g for (k, _), g in sorted(groups.items()) if k == kind
                and not any(re.search(r"\d+\s*$", norm(f.get("page_section", f.get("section")))) for f in g)]
        entries = profile_entries(prof, key)
        patterns = _WORK_FIELDS if kind == "work" else _EDUCATION_FIELDS
        read = [_row_shows(g, kind) for g in rows]
        # each row's employer (or school), title and dates
        shown = [(said.get(name_attr, ""), said.get("title", ""), {p: said[p] for p in ("start", "end") if said.get(p)})
                 for said, _ in read]
        given = _row_matches(shown, entries, name_attr)
        # (never a job twice: an entry whose title a row that matched none shows is taken to be there already)
        there = {_row_title(t) for i, (_, t, _) in enumerate(shown) if t and i not in given}
        left = [n for n, e in enumerate(entries)
                if n not in given.values() and _row_title(e.get("title")) not in there - {""}]
        # (those that show something first, so an empty one never takes the entry whose dates another shows)
        for i in sorted((i for i, (name, title, _) in enumerate(shown) if not name and not title),
                        key=lambda i: not any(read[i])):
            if (its := next((n for n in left if _may_be(entries[n], *read[i])), None)) is not None:
                given[i] = its
                left.remove(its)
        others = [i for i in range(len(rows)) if i not in given]
        names = dict(zip(others, _row_names([shown[i] for i in others],
                                            "Another job" if kind == "work" else "Another school", title_of)))
        for i, g in enumerate(rows):
            bare: dict[tuple[str, str], int] = {}
            for f in g:
                new: dict = {**f, "page_section": f.get("page_section", f.get("section"))}
                new.pop("whose", None)
                if f["row"].get("id"):
                    new["row_key"] = f"row {f['row']['id']}"
                part, dates = _date_part(f), str(new["page_section"] or "")
                if part and not f.get("sublabel") and _row_attr({"label": f.get("label")}, patterns) is None \
                        and _row_attr({"label": dates}, patterns) in ("start", "end"):
                    # ("Month" in a group headed "Start Date", said as Workday's is: the start's month and the end's
                    # are two questions)
                    new["label"], new["sublabel"] = dates, part.capitalize()
                elif part and _row_attr(f, patterns) is None:
                    # (one under no heading at all: the row's second "Month" is another question than its first, said
                    # so on the card)
                    asked = norm(clean_label(f.get("label") or "")), norm(f.get("sublabel"))
                    bare[asked] = bare.get(asked, 0) + 1
                    if bare[asked] > 1:
                        nth = {2: "second", 3: "third"}.get(bare[asked], f"{bare[asked]}th")
                        new["label"] = f"{clean_label(f.get('label') or '')} ({nth} in this row)"
                if i in given:
                    new["section"] = f"{title_of} {given[i] + 1}"
                    value = str(f.get("value") or "")
                    attr = _row_attr(f, patterns)
                    if kind == "work" and f.get("kind") in ("text", "textarea") and attr != "company" \
                            and value and norm(value) == norm(shown[i][0]) \
                            and not _SELF_EMPLOYED.fullmatch(norm(value)):
                        new["value"], new["echo"] = "", True
                    elif f.get("kind") == "text" and not f.get("readonly") and not is_empty_value(value) \
                            and not is_present(value) and held_jobs_end(new, prof):
                        # (the end a site gave a job still held, its reading of "Present": taken out, and asked only
                        # where the row has no "I currently work here" to say it)
                        new["value"], new["echo"] = "", True
                        new["required"] = bool(f.get("required")) and not any(
                            _row_attr(other, patterns) == "current" for other in g)
                else:
                    # (never ending in a number, which would read as a numbered block: _entry_slot)
                    new["whose"] = names[i]
                    other = "job" if kind == "work" else "school"
                    new["section"] = f"Another {other} on the form{_lettered(others.index(i))} ({title_of.lower()})"
                changed[id(f)] = new
    return [changed.get(id(f), f) for f in fields]


# The heading of a block about one job of the person's ("Current Employment", "Most Recent Employer"), by which alone an
# employer's box in it says that the rest is that employer's
_JOB_SECTION = re.compile(r"\b(?:employment|employer|work history|job history|work experience)\b")
# What a block about a job asks of the employer beside what _WORK_FIELDS names, which is as often asked of the person
_AN_EMPLOYERS = re.compile(r"(?:employer s |company )?(?:name|street|state|province|country|county|state province|"
                           r"state region)")
# ...and what's asked of the job applied for, not a past one
_HOPED_FOR = re.compile(r"\b(?:desired|expected|preferred|available|earliest|requested)\b")
_PICKED_OR_TYPED = ("text", "textarea", "select", "listbox", "combobox")
# A job's title, and an employer's name, as the form reader's rows are known by (formjs.ROW_WORDS_JS)
_A_JOBS_TITLE = re.compile(r"(?:(?:your|most recent|previous|past|last|name of) )*(?:(?:job|position|role|work) )?"
                           r"(?:title|position|role)(?: (?:or )?(?:title|position|role))?(?: (?:name|held))?")
_AN_EMPLOYERS_NAME = re.compile(r"(?:(?:your|most recent|previous|past|last|name of(?: the)?) )*"
                                r"(?:company|employer|organi[sz]ation)"
                                r"(?: (?:or )?(?:company|employer|organi[sz]ation))?(?: name)?")


def _beside_employers(fields: list[dict], prof: Profile) -> list[dict]:
    """A block about one job that the page neither numbers nor repeats (a "Current Employment" with Employer, Position,
    Address and Phone; a reference's Company, Title and Phone under a bold line): what stands with its employer's box is
    that employer's, never the person's own address or phone. Where the employer shown is one of the profile's, its
    dates (and under a job's own heading the rest) are that job's; any other is asked, as that employer's (`whose`), for
    this application alone. Its dates are never another job's: one the desk put in while the employer wasn't known is
    taken out again (`echo`)."""
    asked = [norm(re.sub(r"\([^)]*\)", " ", clean_label(f.get("label") or ""))) for f in fields]  # (a note aside)
    if not any(_AN_EMPLOYERS_NAME.fullmatch(label) for label in asked):
        return fields
    out = [f if not str(f.get("row_key") or "").startswith("block ") else
           {**{k: v for k, v in f.items() if k not in ("whose", "row_key", "page_section")},
            "section": f.get("page_section")} for f in fields]
    blocks: list[dict[str, Any]] = []
    now: dict[str, Any] | None = None
    for i, f in enumerate(out):
        label, section = norm(clean_label(f.get("label") or "")), f.get("section")
        if f.get("row") or f.get("whose") or (_numbered_block(f) or ("", 0))[1]:
            now = None
            continue
        typed = f.get("kind") in _PICKED_OR_TYPED
        said = "" if not typed else "company" if _AN_EMPLOYERS_NAME.fullmatch(asked[i]) \
            else "title" if _A_JOBS_TITLE.fullmatch(asked[i]) else ""
        attr = _entry_attr(f, "work_history")
        if now is not None and (section != now["section"] or said in now
                                or not section and not said and attr is None and not _AN_EMPLOYERS.fullmatch(label)):
            now = None
        if said and now is None:
            now = {"section": section, "boxes": []}
            blocks.append(now)
        if now is None:
            continue
        if said:
            now[said] = i
        elif typed and "?" not in str(f.get("label") or "") and not _HOPED_FOR.search(label) and (
                attr in ("skip", "location", "start", "end") or _AN_EMPLOYERS.fullmatch(label)):
            now["boxes"].append((i, attr))
    entries = profile_entries(prof, "work_history")
    for n, block in enumerate(blocks):
        section = str(block["section"] or "")
        a_job = bool(_JOB_SECTION.search(norm(section)))
        if "company" not in block or "title" not in block and not a_job or _SOMEONE_ELSE.search(norm(section)):
            continue  # (a reference's own section: nothing of the person's goes there already)
        shown = {k: "" if is_empty_value(v := out[block[k]].get("value")) or unset_choice(out[block[k]]) else str(v)
                 for k in ("company", "title") if k in block}
        first = {i: entries[0] for i, attr in block["boxes"] if entries and not section and attr in ("start", "end")
                 and _shows_entrys(out[i], entries[0], attr)}  # (what _with_context gives one under no heading)
        dates = {attr: str(out[i]["value"]) for i, attr in block["boxes"] if attr in ("start", "end") and i not in first
                 and not _date_part(out[i]) and not is_empty_value(out[i].get("value"))}
        its = _row_matches([(shown["company"], shown.get("title", ""), dates)], entries, "company").get(0) \
            if shown["company"] else None
        for i, attr in block["boxes"]:
            f = out[i]
            if attr in ("start", "end") and not section and not shown["company"]:
                continue  # (the profile's first job's, until the employer says another: _with_context)
            new = {**f, "page_section": f.get("section"), "row_key": f"block {section} {n}"}
            if its is not None and (a_job or attr in ("start", "end")):  # (a reference may work where they do)
                new["section"] = f"Work Experience {its + 1}"
            else:
                new["whose"] = shown["company"] or section or f"The employer above{_lettered(n)}"
            if i in first and (its is None or not _shows_entrys(f, entries[its], str(attr))):
                new["value"], new["echo"] = "", True
            out[i] = new
    return out


def _shows_entrys(f: dict, entry: dict, attr: str) -> bool:
    """Does a date box show this entry's own date, or the part of it the box takes?"""
    given = _date_value(f, entry_dates(entry)[attr == "end"])
    return bool(given) and not is_empty_value(f.get("value")) and (
        norm(f["value"]) == norm(given) or _date_part(f) == "month" and month_named(f["value"]) == month_named(given))


# What a question about a box of one of Phenom's pages carries beside its words: whose job or school it is about, and
# that it takes a date
TAKES = ("date", "input_type", "numeric")  # what a box to type in takes: a date in its own form, a number
# with_address's marks, which keep the person's unit out of a box that isn't theirs
UNIT_MARKS = ("not_own_unit", "other_home")
PHENOMS = ("phenom", "whose", "row_key", "sublabel", "role", "date", "input_type")


def asked_with(f: dict, keys: Iterable[str]) -> dict:
    """What of a box its question on the card carries: these of its keys, and Phenom's own (PHENOMS), where it has
    them."""
    keys = (*keys, *UNIT_MARKS, *(PHENOMS if f.get("phenom") else ()))
    return {k: f[k] for k in keys if f.get(k) not in (None, [])}


# What a row's box is given by its row (_with_rows), for everything that reads a page
_ROWS_OWN = ("section", "page_section", "whose", "row_key", "label", "sublabel")


def in_rows(fields: list[dict], prof: Profile) -> list[dict]:
    """The page's boxes with their rows' words (_with_rows: `whose` too) and nothing else changed, for everything
    that reads a page: a card's question carries them, and the person's answer is found by them again (placed_key)."""
    return with_schools([f if new is f else {**{k: v for k, v in f.items() if k not in ("whose", "row_key")},
                                             **{k: new[k] for k in _ROWS_OWN if k in new}}
                         for f, new in zip(fields, _with_rows(fields, prof))])


def _with_context(fields: list[dict]) -> list[dict]:
    """Greenhouse-style forms put School, Degree, Discipline and "Start date year" together
    with no section heading: they're one school's, the first in the profile's education
    history, so its school is never given another school's degree. Unsectioned dates right
    after a job's boxes are that job's: a box of a block of its own, or another question
    between (an availability "Start Date" further down), ends the guess."""
    out, block, school = [], None, False
    for f in fields:
        label = norm(clean_label(f.get("label") or ""))
        if f.get("section") or f.get("other_row") or not (
                _EDU_START.match(label) or _EDU_FIELD.match(label) or _JOB_FIELD.match(label)
                or _DATE_PART.match(label) or _IN_BLOCK.match(label)):
            block, school = None, False
        else:
            if _EDU_START.match(label):
                block, school = "Education 1", True
                f = {**f, "section": block}
            elif _EDU_FIELD.match(label):
                if block == "Education 1" and school:
                    f = {**f, "section": block}
                else:  # a Degree with no School before it is the person's highest; its dates a school's
                    block, school = "Education 1", False
            elif _JOB_FIELD.match(label):
                school = False
                block = "Work Experience 1"
            elif block and _DATE_PART.match(label) and not f.get("whose"):
                f = {**f, "section": block}
        out.append(f)
    return out


def unset_choice(f: dict) -> bool:
    """A list still on its own first choice, where that says nothing is chosen: Taleo's "Not Specified" (Kforce's
    Closest Metropolitan City: Country, State/Province and Region, live run 10, Oct 2026), read as answered. A
    "Not Specified" picked further down a list (a self-identification's decline) is an answer. And a required list of
    any kind that shows it and that the page still marks wrong: the page says nothing is chosen there."""
    options = f.get("options") or []
    value = norm(f.get("value"))
    if value not in ("not specified", "unspecified"):
        return False
    if f.get("invalid") and f.get("required") and f.get("kind") in ("select", "listbox", "combobox"):
        return True
    return f.get("kind") == "select" and bool(options) and norm(options[0]) == value


def site_default(f: dict) -> bool:
    """A list on its first choice that has no empty one to start on (a gender list opening on "Male", a country code
    on "Afghanistan +93"): the site's own default, which no one chose. Read as answered, it went out as the person's
    answer, whatever the profile said. Once only (`judged`: the desk marks the list): a pick of it after that is the
    person's (the review)."""
    options = [str(o) for o in f.get("options") or []]
    return f.get("kind") == "select" and not f.get("multiple") and not f.get("judged") and len(options) > 1 \
        and norm(f.get("value")) == norm(options[0]) and not any(is_empty_value(o) for o in options)


# A country list, the address's or the phone's dial code's, by its label
_COUNTRY_LIST = re.compile(r"^(country|country region|country or region|country territory|country of residence|"
                           r"(phone )?country (phone |dial(ing)? |calling )?code|"
                           r"((mobile|cell(ular)?|home|primary|contact) )?(tele)?phone (number|no) "
                           r"(country |dial(ing)? |calling )code)$")


# The person's own address or phone, where a country list is theirs today: a section naming one, or none at all
# (Workday's Country heads My Information on its own); never a past job's, a school's, a previous or another's address
_THEIR_COUNTRY = re.compile(r"\b(address|contact|personal|my information|phone|home|residence|legal name)\b")
_NOT_THEIRS_NOW = re.compile(r"\b(previous|prior|former|past|mailing|billing|shipping|emergency|reference|relative|"
                             r"preferred|desired|job|work|relocat\w*|other|alternate|temporary|secondary)\b")
# Dial codes several countries share: the code alone doesn't say the country (a US number under Canada's +1 is
# refused as "not valid for this region", as run 118's under Mexico's was)
_SHARED_CODES = {"1", "7", "44", "47", "61", "262", "590", "599"}
_DIAL_CODE = re.compile(r"\(\s*\+?\s*(\d{1,4})\s*\)|\+\s*(\d{1,4})")


def preset_key(f: dict) -> str:
    """A country list's place in a job, by its label and section (its id changes when the page draws it again)."""
    return f"{norm(clean_label(f.get('label') or ''))}|{norm(f.get('section') or '')}"


def preset_country(f: dict, prof: Profile, done: set[str] | frozenset[str] = frozenset()) -> bool:
    """A country list a site opened on a country, which no one chose: Onto Innovation's Workday on Mexico (the live
    check's run 118, Oct 16), with Mexico's name boxes and its +52 dial code under it, for a profile in the United
    States (its phone number then refused as "not valid for this region"). Read as answered, it stayed. The profile's
    country goes in where it's another, once a job (`done`: the lists already looked at in it, by preset_key, kept by
    the server for the job, so a pick since is the person's however the page draws it again). Only the person's own
    address or phone country (a section naming one, or none); never a select with an empty choice to start on (someone
    picked what it shows)."""
    section = norm(f.get("section") or "")
    if (section
            and (not _THEIR_COUNTRY.search(section) or _NOT_THEIRS_NOW.search(section) or _PAST_BLOCK.search(section))):
        return False
    if f.get("kind") == "select" and any(is_empty_value(o) for o in f.get("options") or []):
        return False
    return f.get("kind") in ("select", "listbox", "combobox") and not f.get("multiple") and not f.get("judged") \
        and bool(prof.get("personal.address.country")) and preset_key(f) not in done \
        and bool(_COUNTRY_LIST.match(norm(clean_label(f.get("label") or ""))))


def same_country(a: Any, b: Any, dial: bool = False) -> bool:
    """"United States" is "United States of America", and "United States of America (+1)" is "USA +1": the same
    country (and the same dial code, where both say one). A dial code's list (`dial`), or a side saying only its code
    ("+1"), is the same where the codes are, and for a code several countries share, the names too: a US number under
    Canada (+1) is refused for its region."""
    codes = [[a or b for a, b in _DIAL_CODE.findall(str(x))] for x in (a, b)]
    names = [canonical_country(_DIAL_CODE.sub(" ", str(x)).strip(" -")) for x in (a, b)]
    if codes[0] and codes[1] and (not names[0] or not names[1] or dial and not set(codes[0]) & _SHARED_CODES):
        return codes[0] == codes[1]
    return names[0] == names[1] and (not codes[0] or not codes[1] or codes[0] == codes[1])


_COMMON_KEPT: tuple[Any, list[dict[str, Any]]] | None = None


# The common questions' order (common_questions). For hourly work (the setup's path): what hourly forms ask first, in
# this order, and the government's last; every other question, and every other path, by how many applications asked it
# (question_bank.yaml's seen), the bank's own order among those asked as often
_HOURLY_FIRST = ("weekends", "holidays", "hours_per_week", "open_availability", "stand_long", "lift_50", "uniform",
                 "drug_test")
_HOURLY_LAST = ("government_employee", "prominent_government_position")


def _asked_order(q: dict[str, Any], hourly: bool) -> tuple[int, int]:
    if hourly and q["id"] in _HOURLY_FIRST:
        return 0, _HOURLY_FIRST.index(q["id"])
    return 2 if hourly and q["id"] in _HOURLY_LAST else 1, -(q.get("seen") or 0)


# What an application hardly ever asks (the government's, a board's, Medicare's): last on the card
_RARELY = ("government_employee", "board_of_directors", "prominent_government_position", "medicare_exclusion")
# A question about a record, of those only the card asks (for_the_card)
_A_RECORD = ("felony",)


def for_the_card(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The common questions (common_questions, in their order) as the Your answers card and Apply's window ask them: the
    ones no application of the nightly's asked (`seen` 0) after the others, but for what hourly forms ask first, then
    the rare ones, and last of all the card's own (`card_only`), those about the work itself first for a technician and
    the one about a record first for the rest, whose forms ask it more."""
    path = config.desk_setup()["path"]

    def place(q: dict[str, Any]) -> tuple[int, int]:
        if q.get("card_only"):
            return 3, int((q["id"] in _A_RECORD) == (path == "technician"))
        return (2 if q["id"] in _RARELY
                else int(not q.get("seen") and not (path == "hourly" and q["id"] in _HOURLY_FIRST))), 0
    return sorted(questions, key=place)


def not_the_cards_own(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The common questions asked anywhere but on the card (setup, before Apply): none the card alone asks
    (`card_only`), but one of those the person has answered, which is theirs to see."""
    return [q for q in questions if not q.get("card_only") or q.get("answer") not in (None, "")]


def _oldest_first(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The age questions among these, in the places they have, the oldest first: a Yes to it answers the younger ones
    (yes_from), which are then not asked."""
    ages = iter(sorted((q for q in questions if q["id"] in _AGES), key=lambda q: -_AGES[q["id"]]))
    return [next(ages) if q["id"] in _AGES else q for q in questions]


def common_questions_now(prof: Profile) -> list[dict[str, Any]]:
    """common_questions for `prof` (from Profile.load), kept until the profile, the answers or the bank change, or the
    day does: the desk's page asks at every poll. Kept by what `prof` was made from, so a file saved since it was read
    is seen next time."""
    global _COMMON_KEPT
    if prof.made_from is None:  # (not read from the person's files: nothing to keep it by)
        return common_questions(prof)
    key = (prof.made_from, date.today(), config.desk_setup()["path"])
    if _COMMON_KEPT is None or _COMMON_KEPT[0] != key:
        _COMMON_KEPT = (key, common_questions(prof))
    return [{k: list(v) if isinstance(v, list) else v for k, v in q.items()} for q in _COMMON_KEPT[1]]


def profile_answers_it(prof: Profile, q: dict[str, Any]) -> bool:
    """Is this common question (config.question_bank) not to be asked of the person: one their profile or their other
    answers answer already (asked in its example's words), or one they aren't asked (_not_asked)?"""
    try:
        if _not_asked(prof, q) or _implied(prof, q) is not None or _line_answers(prof, q):
            return True
        label = q.get("example") or q["ask"]
        # (as a box, and for a question with choices as a list of them too: the profile's background answers
        # only lists, "Have you ever served in the U.S. military?" from background.military: the review of 0.4.55)
        asked = [{"kind": "text", "label": label}]
        if q.get("choices"):
            asked.append({"kind": "radio_group", "label": label, "options": [str(c) for c in q["choices"]]})
        return any(_resolve_field(f, prof) is not None for f in asked)
    except Exception:  # a profile the rules can't read for it: asked, as before
        return False


def common_questions(prof: Profile) -> list[dict[str, Any]]:
    """The common questions (data/question_bank.yaml) the person is asked, on the desk's card and in setup, in the
    order asked (_asked_order): each with their answer where they gave one, and not one their profile or their other
    answers answer already (asked in its example's words), or one they aren't asked (_not_asked), unless they answered
    it anyway. The bank's patterns stay here."""
    hidden = ("match", "example", "plain", *config.BANK_RULES)
    hourly = config.desk_setup()["path"] == "hourly"
    asked = [{k: v for k, v in q.items() if k not in hidden}
             for q in sorted(config.question_bank(), key=lambda q: _asked_order(q, hourly))
             if q.get("answer") not in (None, "") or not profile_answers_it(prof, q)]
    for q in asked:  # (one answered on the card that the profile has a line for: the line's words, the newest)
        entry = next((e for e in config._bank_entries() if e["id"] == q["id"]), {})
        if q.get("answer") not in (None, "") and _line_answers(prof, entry):
            q["answer"] = str(prof.get(entry["from_profile"]))
    return _oldest_first(asked)


# The kinds of box a saved draft's answer is checked in against the profile's (plan_autofill's refresh): never a file
# (the draft's upload stays), a password, a group of check boxes, a list of several choices, nor a search prompt
# (Workday's School or Skills: a pick there adds to what it holds)
_REFRESHED_KINDS = {"text", "textarea", "select", "radio_group", "listbox", "combobox", "checkbox"}


# An answer that's a number written any way: a ZIP, a phone number, a salary ("$65,000"), a year
_NUMBERISH = re.compile(r"[\s$€£+()#.,/-]*\d[\d\s$€£+()#.,/-]*[kK]?")
# A phone number's country code before it ("+1 480-555-0123", "1-480-555-0123")
_DIAL_PREFIX = re.compile(r"^\s*(?:\+\s*\d{1,3}|1)[\s.)-]+(?=\(?\d{3})")
# A block of the form for one of the profile's entries (Work Experience 2's "work_history[2].title")
_ENTRY_RULE = re.compile(r"(work_history|education_history)\[(\d+)\]\.(\w+)")


def _same_number(said: str, given: str) -> bool:
    """Is the number a box shows the profile's? The same digits, or the profile's followed by more set apart from them
    (a ZIP+4's "85225-1234", a phone's "480-555-0123 ext 45", a salary's "$65,000.00"; never "650000" for "65000"), or
    the same value ("3.40" for "3.4")."""
    try:
        if float(re.sub(r"[$€£,\s]", "", said)) == float(re.sub(r"[$€£,\s]", "", given)):
            return True
    except ValueError:
        pass
    g = re.sub(r"\D", "", given)
    places = [i for i, ch in enumerate(said) if ch.isdigit()]
    s = "".join(said[i] for i in places)
    if not g or not s.startswith(g):
        return False
    if len(s) == len(g):
        return True
    between = said[places[len(g) - 1] + 1:places[len(g)]]  # (what parts the profile's digits from the rest)
    return bool(between) and not re.fullmatch(r"[,\s]*", between)


def _same_place(said: str, given: str) -> bool:
    """The same place, written another way: "Chandler, AZ" for "Chandler", "Chandler, Arizona" for "Chandler, AZ",
    "United States of America" for "United States". (Not a street address: _same_address.)"""
    a, b = ([_place_part(p) for p in _place_parts(x)] for x in (said, given))
    short, long = sorted((a, b), key=len)
    return bool(short) and long[:len(short)] == short or same_country(said, given)


def _same_address(said: str, given: str) -> bool:
    """The same street address, the whole of it, its case, punctuation and abbreviations aside ("100 West Main Street"
    is "100 W Main St"; "100 W Main St, Apt 5" is not "100 W Main St")."""
    return bool(_place_part(given)) and _place_part(said) == _place_part(given)


_UNIT_WORD = re.compile(r"^(apt|unit|ste)(?: (?:no|number))? ?(?=\w)")


def _same_unit(said: str, given: str) -> bool:
    """The same apartment or unit: "Apartment 12", "#12" and a bare "12" are "Apt. 12"; "Unit 12" isn't."""
    a, b = (_place_part(x) for x in (said, given))
    words = {m[1] for x in (a, b) if (m := _UNIT_WORD.match(x))}
    return bool(b) and len(words) < 2 and _UNIT_WORD.sub("", a) == _UNIT_WORD.sub("", b)


def _shows_both(said: str, prof: Profile) -> bool:
    """Does a street's box show the person's street and their unit, the two together?"""
    street, unit = prof.home_address
    shown, own = _place_part(said), _place_part(street)
    return bool(unit and own) and shown.startswith(f"{own} ") and _same_unit(shown[len(own) + 1:], unit)


def with_address(fields: list[dict], prof: Profile, again: Collection[str] = ()) -> list[dict]:
    """Each box for the person's street beside the one for their apartment or unit (just after it, or just before),
    each told of the other: the street's box has the other's id and what it shows (`unit_box`), and the unit's says
    where the street's already shows both (`unit_above`; never one in `again`, whose answer is given again). Only boxes
    the rules give the person's own home, in one section, and only where what would go in the unit's box is their unit:
    any other box is marked `not_own_unit`, which the profile's unit never goes into, and one of another or an earlier
    home `other_home`, whose street is given without it. Nothing where the profile has no unit."""
    unit = prof.home_address[1]
    if not unit:
        return fields
    labels = [norm(_without_notes(clean_label(f.get("label") or f.get("name") or ""))) for f in fields]
    sections = [norm(_section_words(f.get("section"))) for f in fields]
    named = [bool(re.search(_NOT_HOME, label)) for label in labels]
    aside = [bool(re.search(_OTHER_HOME, section)) for section in sections]
    elsewhere = [a or b for a, b in zip(named, aside)]

    def takes(i: int, rule: str) -> bool:
        f = fields[i]
        if elsewhere[i] or f.get("aside") or f.get("kind") not in ("text", "textarea", "combobox"):
            return False
        if rule == "address2" and (f.get("disabled") or f.get("readonly")):
            return False
        ans = resolve_field({**f, "options": []}, prof)
        if ans is None:
            return False
        if rule == "address1":
            # (or the person's own street, remembered for this box without the unit)
            return ans.rule == rule or ans.rule.startswith("answers[") and _same_address(str(ans.value),
                                                                                         prof.home_address[0])
        # (a remembered answer for the box goes in it: the unit's box only where that is their unit)
        return (ans.rule == rule or ans.rule.startswith("answers[")) and _same_unit(str(ans.value), unit)

    # (a section's words alone drop the unit from a street, and quiet the look, only where the form has another street
    # box that is the person's own: else the whole address goes in)
    homes = any(re.search(r"\b(?:address|street)\b", labels[i]) and takes(i, "address1") for i in range(len(fields)))
    out = [{**f, "not_own_unit": True, **({"other_home": True} if named[i] or aside[i] and homes else {})}
           for i, f in enumerate(fields)]

    def pair(street: int, box: int) -> None:
        f, above = fields[box], fields[street]
        out[street]["unit_box"] = {"id": f.get("id"), "value": f.get("value")}
        del out[box]["not_own_unit"]
        if above.get("id") not in again and _shows_both(str(above.get("value") or ""), prof) \
                and (is_empty_value(f.get("value")) or _same_unit(str(f.get("value")), unit)):
            out[box]["unit_above"] = True

    # (the unit in a box of the person's own that isn't paired: in the form all the same)
    if any(not elsewhere[i] and not f.get("aside") and _UNIT_WORD.match(_place_part(str(f.get("value") or "")))
           and _same_unit(str(f.get("value")), unit) for i, f in enumerate(fields)):
        for f in out:
            f["unit_shown"] = True
    street = before = -1  # the person's own street box, or a unit's box that came with none before it
    others = False  # is the last street box another's? A unit box after it is that one's
    for i, f in enumerate(fields):
        label = labels[i]
        if re.search(_UNIT_BOX, label) and len(label) <= 45:
            if street >= 0:
                if sections[i] == sections[street] and takes(i, "address2"):
                    pair(street, i)
                    street = -1
            elif not others:
                before = i
        elif f.get("kind") in ("text", "textarea", "combobox") and re.search(r"\b(?:address|street)\b", label) \
                and not re.search(r"\b(?:e ?mail|web|url|linkedin)\b", label):
            if takes(i, "address1"):
                street, others = i, False
                if before >= 0 and before == i - 1 and sections[i] == sections[before] \
                        and not re.search(r"\b(?:address|street)\b", labels[before]) and takes(before, "address2"):
                    pair(i, before)
                    street = -1
            elif not f.get("options") and not re.search(r"\btype\b", label):
                # (a list or a tick about the address is no other street: "Address Type" ends nothing)
                street, others = -1, True
        elif re.search(r"\b(?:address|street)\b", label) and f.get("kind") not in ("text", "textarea", "combobox"):
            continue  # (a list or a tick about the address)
        elif elsewhere[i] or len(label) > 45 or not re.search(_ADDRESS_PART, label):
            street, others = -1, True  # (no part of an address: a unit box after it is something else's)
    return out


def unit_left_out(f: dict, prof: Profile, job: dict | None) -> str:
    """The person's whole address, where a box (as with_address has it) shows their street without their apartment or
    unit and no box of the form shows that either; "" otherwise."""
    street, unit = prof.home_address
    if not unit or f.get("other_home") or not isinstance(f.get("value"), str) or not _same_address(f["value"], street):
        return ""
    box = f.get("unit_box")
    if box is not None and _same_unit(str(box.get("value") or ""), unit):
        return ""
    if box is None and (f.get("unit_shown") or _UNIT_LEFT_OUT.search(f.get("label") or "")):
        return ""  # (the box says to leave it out, and the form has none for it)
    ans = resolve_field(f, prof, job)
    return config.whole_address(street, unit) if ans is not None and ans.rule == "address1" else ""


def _same_zip(said: str, given: str) -> bool:
    """The same ZIP: its digits, or a ZIP+4's first 5 where one side has 5 ("85225-1234", "85225 1234" are "85225")."""
    a, b = re.sub(r"\D", "", said), re.sub(r"\D", "", given)
    if not a or not b:
        return False
    return a == b or (len(a) == 5 or len(b) == 5) and len(a) in (5, 9) and len(b) in (5, 9) and a[:5] == b[:5]


# A saved answer's box that holds the person's own words (a sentence, more than a few words): never one of their saved
# answers in its place, whose pattern only roughly matched the question ("clean ?room" for "Please describe your clean
# room experience": the review of note 38's refresh)
_WORDS_OF_THEIR_OWN = re.compile(r"[.!?;,]\s*\w|\w\s+\w+\s+\w+\s+\w")


def _saved_for(f: dict, ans: Answer, prof: Profile) -> bool:
    """Was this saved answer (answers.yaml's, rule "answers[<match>]") given for this very question: answered in the Job
    Desk to these words, or saved under the pattern of these words alone? Never a hand-written pattern, a common
    question's (the question bank's), nor any other loose match."""
    m = re.fullmatch(r"answers\[(.*)\]", str(ans.rule), re.S)
    if m is None:
        return True  # (not a saved answer)
    labels = {_bare_question(f.get("label") or ""), _bare_question(_without_notes(f.get("label") or ""))}
    for item in _listed(prof.get("answers")):
        if not isinstance(item, dict) or str(item.get("match")) != m.group(1) or item.get("bank"):
            continue
        if item.get("study"):
            if high_school_study(f, prof):
                return True
            continue
        if item.get("question") and _bare_question(str(item["question"])) in labels:
            return True
        if str(item.get("match")) == config.question_pattern(f.get("label") or ""):
            return True
    return False


def _same_url(said: str, given: str) -> bool:
    """"linkedin.com/in/someone" is "https://www.linkedin.com/in/someone/"."""
    def bare(u: str) -> str:
        return re.sub(r"^(?:https?://)?(?:www\.)?", "", u.strip().lower()).rstrip("/")
    return bool(bare(given)) and bare(said) == bare(given)


def _entry_blocks(fields: list[dict], prof: Profile, job: dict | None, file_inputs: int) -> set[str]:
    """The form's blocks for the profile's entries (a job's, a school's: matched to them by their place, the second
    block to the second entry) whose employer or school box shows that entry's: only those are blocks of that entry. A
    draft's blocks in another order (or a job left out) hold another entry's (the review of note 38's refresh)."""
    ok: set[str] = set()
    off: set[str] = set()
    for f in fields:
        if not f.get("section") or is_empty_value(f.get("value")):
            continue
        ans = resolve_field(f, prof, job, file_inputs)
        m = _ENTRY_RULE.fullmatch(ans.rule) if ans is not None else None
        if ans is None or m is None or m.group(3) not in ("company", "employer", "school"):
            continue
        same = choose_option(str(ans.value), [str(f["value"])], names=True) is not None
        (ok if same else off).add(str(f["section"]))
    return ok - off


def _differs(f: dict, prof: Profile, job: dict | None, file_inputs: int, blocks: set[str]) -> Answer | None:
    """The profile's answer for a box that shows another (a saved draft's, given on an earlier visit, issue #112, note
    38: the work descriptions changed in the profile since), or None: where the profile doesn't answer it, or what it
    shows says the same (a number, a place, a date, an address written another way: _same_number, _same_place), or
    in a block whose employer or school isn't the entry's (`blocks`: _entry_blocks). Never a self-identification
    answer (one the person declined to give at this employer stays declined) nor how they heard of the job: those
    the draft's stay. The person's own saved answers (answers.yaml's) go in where the draft shows another only where
    they were given for this very question (_saved_for), never into a box of the person's own words (a text area, a
    sentence), and a text starting with the same yes or no is the same answer."""
    if f.get("kind") not in _REFRESHED_KINDS or f.get("search") or f.get("multiple"):
        return None
    ans = resolve_field(f, prof, job, file_inputs)
    if ans is None or ans.value in (None, "", SKIP) or is_eeo_rule(ans.rule) \
            or is_how_heard(ans.rule, clean_label(f.get("label") or "")):
        return None
    if _ENTRY_RULE.fullmatch(ans.rule) and str(f.get("section") or "") not in blocks:
        return None
    shown = f.get("value")
    if f.get("kind") == "checkbox":
        return ans if isinstance(ans.value, bool) and ans.value != bool(shown) else None
    said, given = str(shown if shown is not None else ""), str(ans.value)
    if norm(said) == norm(given):
        return None
    # (the person's own words are typed: a text box's or a text area's; a list's, a radio's or a tick's shown value is
    # one of its own choices, compared as a choice below, whatever its wording: "Yes, but I will need sponsorship" is
    # not the profile's "Yes, I am authorized to work for any employer", the third review)
    typed = f.get("kind") in ("text", "textarea")
    own_words = typed and (f.get("kind") == "textarea" or bool(_WORDS_OF_THEIR_OWN.search(said.strip())))
    if str(ans.rule).startswith("answers[") and (not _saved_for(f, ans, prof) or own_words):
        return None
    if typed and (yes := polarity(given)) is not None:
        if polarity(said) == yes:
            return None  # (the same yes or no, said more fully: "Yes, up to 10 hours a week")
        if own_words and len(given.split()) <= 2:
            return None  # (never a bare yes or no in place of the person's own words: "Yes, within 6 months ...")
    if f.get("role") == "spinbutton":
        a, b = re.sub(r"\D", "", given), re.sub(r"\D", "", said)
        return ans if a and b and int(a) != int(b) else None
    entry = _ENTRY_RULE.fullmatch(ans.rule)
    field_of = entry.group(3) if entry else ans.rule
    if field_of in ("start", "end") and f.get("phenom"):
        said = _phenoms_date(said)
    if field_of in ("start", "end") and parse_month_year(said)[1] and parse_month_year(said) == parse_month_year(given):
        return None
    if field_of in ("postal", "postal_code") and _same_zip(said, given):
        return None
    if field_of in ("address1", "address2"):
        if _same_address(said, given) or field_of == "address1" and _shows_both(said, prof) \
                or field_of == "address1" and f.get("unit_shown") and _same_address(said, prof.home_address[0]) \
                or field_of == "address2" and _same_unit(said, given):
            return None
    elif field_of in ("location", "country", "city", "state", "home_state", "county") and _same_place(said, given):
        return None
    if ans.rule in ("linkedin", "website") and _same_url(said, given):
        return None
    if _NUMBERISH.fullmatch(given) and (_same_number(said, given) or ans.rule == "phone" and (
            _same_number(_DIAL_PREFIX.sub("", said), given) or _same_number(said, _DIAL_PREFIX.sub("", given)))):
        return None
    if not typed:
        # a choice: the option the profile's answer picks among the box's own, against the one shown ("Yes, up to 75%"
        # is not "Yes, up to 25%", which a loose match of the two words took for it); with no options read, the two
        # words alone, matched as a choice is
        options = [str(o) for o in f.get("options") or [] if not is_empty_value(o)]
        picked = choose_option(given, options, major=degree_major(ans.rule, prof)) if options else None
        if picked is not None:
            return None if norm(picked) == norm(said) else ans
        if choose_option(given, [said], exact_only=True) is not None:
            return None
    return ans


def said_the_same(said: str, given: str) -> bool:
    """Do two texts say the same answer, written another way: a number (a phone, a ZIP, a salary), a month and year, a
    place or a street address?"""
    if norm(plain_letters(said)) == norm(plain_letters(given)):
        return True
    if _same_day(said, given) or same_date(said, given) and any(_NO_DAY.fullmatch(s.strip()) for s in (said, given)):
        return True
    if _NUMBERISH.fullmatch(given.strip()) and _NUMBERISH.fullmatch(said.strip()):
        return _same_number(said, given) or _same_number(_DIAL_PREFIX.sub("", said), _DIAL_PREFIX.sub("", given)) \
            or _same_us_number(said, given)
    # (a place where one of the two ends as a place does, in a state or the country: "Nights" is not "Nights, but never
    # on Sundays")
    last = norm(max(said, given, key=lambda s: s.count(",")).rpartition(",")[2])
    place = last in _US_NAMES or last in _STATE_BY_NAME or last.upper() in US_STATES
    return _same_address(said, given) or same_country(said, given) or place and _same_place(said, given)


def same_date(said: Any, given: Any) -> bool:
    """The same month and year, by what both give: "03/01/2021" is 2021-03, and "08/2016" is 2016."""
    (month, year), (due_month, due_year) = month_and_year(said), month_and_year(given)
    return year is not None and year == due_year and (month is None or due_month is None or month == due_month)


# A month and a year, or a year alone
_NO_DAY = re.compile(r"\d{4}(?:[-/.]\d{1,2})?|\d{1,2}[-/.]\d{4}|[a-z]{3,9}\.? \d{4}", re.I)


def _same_day(said: Any, given: Any) -> bool:
    """The same date, both written with the day ("01/04/2027" is 2027-01-04)."""
    days = [_whole_date(v) for v in (said, given)]
    return days[0] is not None and days[0] == days[1]


def _whole_date(value: Any) -> tuple[int, int, int] | None:
    """The year, month and day of a date written with them ("2027-01-04", "1/4/2027", "January 4, 2027"); None for
    anything else."""
    said = str(value if value is not None else "").strip()
    month, year = month_and_year(said)
    if month is None or year is None:
        return None
    rest = [int(n) for n in re.findall(r"\d+", said)]
    rest.remove(year)
    if not re.search(r"[a-z]", said, re.I):  # (the month a number too: the day first only where the first is no month)
        rest = rest[rest[0] <= 12:][:1] if len(rest) == 2 else []
    return (year, month, rest[0]) if len(rest) == 1 else None


# The 1 of a US phone number, set apart from it or not ("+14805550123", "1 (480) 555-0123"): ten digits come after it,
# and no area code begins with a 0 or a 1
_US_CODE = re.compile(r"^\s*\+?\s*1[\s.()-]*(?=[2-9](?:[\s.()-]*\d){9}(?!\d))")


def _same_us_number(said: str, given: str) -> bool:
    return _same_number(_US_CODE.sub("", said), _US_CODE.sub("", given))


def _same_full_name(said: str, prof: Profile) -> bool:
    """Is this the person's full name: as it is, with the last name first ("Rivera, Sam"), or with a middle name or
    initial between that the profile gives, or an initial where it gives none ("Sam J. Rivera")? Never with another
    name in it: "Sam Jones Rivera" may be someone else's last name."""
    last, comma, first = plain_letters(said).partition(",")
    words = norm(f"{first} {last}" if comma else last).split()
    own, middle, family = (norm(plain_letters(prof.get(f"personal.{k}_name"))).split()
                           for k in ("first", "middle", "last"))
    if not own or not family or len(words) < len(own) + len(family) or words[:len(own)] != own \
            or words[-len(family):] != family:
        return False
    between = words[len(own):-len(family)]
    if not between or between == middle:
        return True
    return between == [w[0] for w in middle] if middle else len(between) == 1 and len(between[0]) == 1


def _same_degree(said: str, given: str, major: str = "") -> bool:
    """The same degree, in the form's own words: its level ("Bachelor's Degree" for a Bachelor of Science), as far as it
    went, and its kind where both name one. Never a diploma for a GED, nor a Bachelor of Arts for one of Science, nor a
    degree in a field that is neither the answer's nor the major's."""
    a, b = norm(said), norm(given)
    kinds, due = _degree_kinds(a), _degree_kinds(b)
    if degree_key(a) is None and degree_key(b) is None:  # ("Some college (no degree)" and a list's "Some College")
        return _partial_level(a) is not None and _partial_level(a) == _partial_level(b)
    return degree_key(b) is not None and degree_key(a) == degree_key(b) and _partial_study(a) == _partial_study(b) \
        and _same_schooling(b, a) and not _names_another_field(a, b, major) \
        and (not kinds or not due or bool(set(kinds) & set(due)))


def _in_another_form(f: dict, rule: str, said: str, given: str, prof: Profile) -> bool:
    """Is what a box shows the profile's answer (`given`, by this rule) as a site writes it by itself, from the person's
    resume or their account there: a phone with its country's 1 run on, an employer with "Corporation" after its name,
    a name with the last name first, a place with its country, a degree by its own name, a date with its month? (For the
    look before sending alone: a draft's box that says one is typed again as the profile has it, by _differs.)"""
    entry = _ENTRY_RULE.fullmatch(rule)
    of = entry.group(3) if entry else rule
    if _same_day(said, given):
        return True
    if of == "phone":
        return _own_dial_code(prof) == "1" and _same_us_number(said, given)
    if of in ("company", "employer", "school", "current_company"):
        return _same_employer(said, given)
    if of in ("full_name", "signature"):
        return _same_full_name(said, prof)
    if of == "degree":
        return _same_degree(said, given, degree_major(rule, prof))
    if of == "current_location":  # (a list of countries takes the country alone: Axon's)
        return _same_place(said, given) or f.get("kind") not in ("text", "textarea") \
            and same_country(said, prof.get("personal.address.country") or given)
    return of in ("grad_year", "expected_grad") and same_date(said, given)


# A dial code and nothing more, or with its country's name: "+1", "US +1", "United States (+1)", "+1 United States"
_ONLY_A_DIAL_CODE = re.compile(r"[^\d+()]*(?:\(\s*\+\s*\d{1,4}\s*\)|\+\s*\d{1,4})[^\d+()]*")


def _own_dial_code(prof: Profile) -> str | None:
    """The dial code of the profile's own number, in digits: the one it's written with ("+52 480-555-0123"), else the
    one the profile gives beside it, +1 where it gives none. None for a number run together under a "+" that doesn't
    begin with that code: which of its digits are the code isn't said."""
    phone = str(prof.get("personal.phone") or "").strip()
    given = re.sub(r"\D", "", str(prof.get("personal.phone_country_code", "+1"))) or "1"  # (YAML reads +1 as 1)
    if not phone.startswith("+"):
        return given
    written = re.match(r"\+\s*(\d{1,4})(?!\d)", phone)
    if written:
        return written[1]
    return given if re.sub(r"\D", "", phone).startswith(given) else None


def _under_another_code(shown: str, prof: Profile) -> bool:
    """Is this the profile's own number under another country's dial code ("+44 480 555 0123" for a US one)?"""
    own, typed = _own_dial_code(prof), re.match(r"\s*\+\s*(\d{1,4})(?!\d)(.*)", shown)
    if own is None or typed is None or typed[1] == own:
        return False
    digits = re.sub(r"\D", "", str(prof.get("personal.phone") or ""))
    national = digits.removeprefix(own) if str(prof.get("personal.phone")).strip().startswith("+") else digits
    return bool(national) and re.sub(r"\D", "", typed[2]) == national


def _same_dial_code(shown: str, prof: Profile) -> bool | None:
    """Is the dial code a phone's list shows, alone or with its country, the profile's own number's? None where the
    list shows anything else, or the profile's number doesn't say its code. (Another country of the same code isn't
    theirs: same_country.)"""
    own = _own_dial_code(prof)
    if own is None or not _ONLY_A_DIAL_CODE.fullmatch(shown.strip()):
        return None
    return same_country(shown, f"{canonical_country(prof.get('personal.address.country', ''))} (+{own})", dial=True)


def still_to_come(month: int | None, year: int) -> bool:
    """Is a month and year (the year alone where it gives no month) later than this one, or may it be?"""
    today = date.today()
    return (year, month or 13) > (today.year, today.month)


def entry_date(f: dict, prof: Profile) -> tuple[bool | None, str] | None:
    """For a From or To box in the numbered block of one of the profile's jobs or schools: does it show that entry's
    date, in whatever form (month_and_year; a box for the month or the year alone, by that part), and what the
    profile's is, in words. A month that only one side gives is no difference ("08/2016" for 2016). An end is never
    that of a job still held (UKG read the resume's "Present" as this month), nor "Present" that of one that's over; a
    school still attended may show when it is to end. Neither (None) for a day's box, and where either can't be read.
    None for any other box."""
    slot = _entry_slot(f, prof)
    if slot is None or slot[3] not in ("start", "end") or not 0 < slot[1] <= len(slot[2]):
        return None
    entry, shown = slot[2][slot[1] - 1], _phenoms_date(f.get("value")) if f.get("phenom") else f.get("value")
    part = next((p for p in ("month", "year", "day") if re.search(rf"\b{p}\b", _date_part(f))), "")
    said = (None, None) if part == "day" else (month_named(shown), None) if part == "month" else month_and_year(shown)
    if slot[3] == "end" and still_held(entry):
        if is_present(shown):
            return True, "present"
        to_come = slot[0] == "education_history" and (said[1] is None or still_to_come(said[0], said[1]))
        return None if said == (None, None) or to_come else False, "present"
    month, year = month_and_year(entry_dates(entry)[slot[3] == "end"])
    if year is None or month is None and f.get("bare_month"):
        return None, ""  # (a month the site shows where the profile gives only a year: it may have made it up)
    due = {"month": _MONTH_NAMES[month - 1].capitalize() if month else "", "year": str(year), "day": ""}.get(
        part, f"{month:02d}/{year}" if month else str(year))
    if said == (None, None):
        return False if slot[3] == "end" and is_present(shown) else None, due
    return said[1] in (None, year) and (None in (said[0], month) or said[0] == month), due


# A label that begins with what it asks for, then tells how to answer ("City: Enter the name of your city only.")
_FIRST_WORDS = re.compile(r"\s*([^:.?!\n]{2,60}?)\s*[:.]\s+(\S.*)", re.S)
# ... whose rest may ask for another person's, or another place than where the person lives
_OF_ANOTHER = re.compile(rf"\b(?:{PEOPLE}|contact|employers?|employment|company|school|college|university|born|birth|"
                         r"previous|prior|former|past|last|jobs? (?:site|location)|stores?|work(?:ed|ing)?|prefer\w*|"
                         r"desired|want|relocat\w*|locations?|plants?|facilit(?:y|ies)|sites?|offices?|licen[sc]e\w*|issued?|"
                         r"incident|sign\w*|agree\w*)\b", re.I)
_WHERE_THEY_LIVE = {"address1", "address2", "city", "state", "postal", "county", "country"}


def _by_its_first_words(f: dict, held: list[str], prof: Profile, job: dict | None, file_inputs: int) -> bool:
    """Does a box no rule answers for show the profile's own, word for word, of what its label's first words ask for: a
    part of the person's address, where the label goes on to say how to fill it in and names other boxes (Five Below's
    City)? Only ever to tell where an answer a page already shows is from, never to fill one in."""
    m = _FIRST_WORDS.match(clean_label(f.get("label") or ""))
    if m is None or len(held) != 1 or _OF_ANOTHER.search(m[2]):
        return False
    ans = resolve_field({**f, "label": m[1]}, prof, job, file_inputs)
    return ans is not None and ans.rule in _WHERE_THEY_LIVE and ans.value not in (None, "", SKIP) \
        and norm(plain_letters(held[0])) == norm(plain_letters(str(ans.value)))


# "Which position are you interested in", "Position applied for": the whole label, asking for the job applied to
_THE_POSITION = re.compile(r"(?:(?:which|what) (?:position|job|role) (?:are you (?:interested in|applying (?:for|to))|"
                           r"did you apply (?:for|to))|(?:position|job|role) (?:applied for|applying for|of interest))")
# (a block of the person's past: its "Position of interest" is that one's)
_OF_THEIR_PAST = re.compile(r"\b(?:work|employ\w*|experience|history|job \d+|reference\w*|education|previous|prior|"
                            r"past)\b")


def _names_the_job(f: dict, held: list[str], job: dict | None, blocks: set[str]) -> bool:
    """Does a box that asks which position is applied for hold this job's own title, the whole of it? A posting's link
    fills it so (Dignity Health's). Never in a row of the person's jobs, and never a near title."""
    section = str(f.get("section") or "")
    title = norm(str((job or {}).get("title") or ""))
    return bool(title) and len(held) == 1 and norm(held[0]) == title and section not in blocks \
        and not _OF_THEIR_PAST.search(norm(section)) \
        and _THE_POSITION.fullmatch(norm(clean_label(f.get("label") or ""))) is not None


def _says_the_employers_site(shown: str, given: str, job: dict | None) -> bool:
    """Is what a how-heard box shows the employer's own site, as the profile's "Company Website" says it: the employer's
    whole name and "website", "site", "career site" or "careers page" ("HonorHealth Website"), nothing more?"""
    if not re.search(r"\b(company|employer|career|careers|corporate)\b.*\b(web ?site|site|page)\b", given, re.I):
        return False
    name = norm(re.sub(r"\([^)]*\)", " ", str((job or {}).get("company") or "")))
    name = re.sub(r"^the | (?:inc|corp|corporation|co|ltd|llc)$", "", name)
    return bool(name) and bool(re.fullmatch(rf"(?:the )?{re.escape(name)} (?:web ?site|site|career site|careers page)",
                                            norm(shown)))


def shows_the_profiles(f: dict, prof: Profile, job: dict | None, file_inputs: int, blocks: set[str]) -> bool | None:
    """Does a box that shows an answer show the profile's: True where it does, however it's written there (_differs's
    tests: a number, a place, a date or an address written another way, the choice the answer picks), False where it
    shows another, None where the profile says nothing of it, or where the two can't be compared (a remembered answer
    given to other words, words of the person's own, a self-identification answered another way before). `blocks`: the
    form's blocks that are the profile's entries' own (as _differs's)."""
    shown = f.get("value")
    held = [str(v) for v in shown] if isinstance(shown, (list, tuple)) else [str(shown if shown is not None else "")]
    ans = resolve_field(f, prof, job, file_inputs)
    if f.get("kind") in ("select", "listbox", "combobox") and len(held) == 1 \
            and (code := _same_dial_code(held[0], prof)) is not None:
        # (the number's country code, in a list of its own: Oracle's, labelled "Phone Number" as the number's box is;
        # read as the box typed in is, whatever kind of list it is)
        of = ans or resolve_field({**f, "kind": "combobox"}, prof, job, file_inputs)
        if of is not None and of.rule in ("phone", "phone_code"):
            return code
    if str(f.get("section") or "") in blocks and (dated := entry_date(f, prof)) is not None and dated[0] is not None:
        return dated[0]
    if ans is None and _by_its_first_words(f, held, prof, job, file_inputs):
        return True
    if ans is not None and ans.rule == "preferred_location" \
            and re.search(r"\bcity\b.*\bstate\b", norm(f.get("label") or "")):
        wanted = [[_place_part(p) for p in _place_parts(str(x))] for x in _listed(prof.get("preferences.locations"))]
        return len(held) == 1 and len(here := [_place_part(p) for p in _place_parts(held[0])]) >= 2 and here in wanted
    if _names_the_job(f, held, job, blocks):
        return True
    if ans is None or ans.value in (None, "", SKIP):
        return None
    if _ENTRY_RULE.fullmatch(ans.rule) and str(f.get("section") or "") not in blocks:
        return None
    given = str(ans.value)
    major = degree_major(ans.rule, prof)
    if len(held) == 1 and re.fullmatch(r"degree|education_history\[\d+\]\.degree", ans.rule) \
            and degree_key(held[0]) and norm(held[0]) != norm(given) and _names_another_field(held[0], given, major):
        return False  # (a degree in another field, however the box lists it)
    if len(held) == 1 and (norm(plain_letters(held[0])) == norm(plain_letters(given))
                           or _in_another_form(f, ans.rule, held[0], given, prof)):
        return True
    if len(held) == 1 and ans.rule == "phone" and _under_another_code(held[0], prof):
        return False
    if len(held) == 1 and f.get("search") and re.fullmatch(r"degree|education_history\[\d+\]\.degree", ans.rule) \
            and (level := degree_key(held[0])) and (own := degree_key(given)) and level != own:
        return False  # (a degree of another level, in a list typed in to search it: the desk types none again there)
    if is_eeo_rule(ans.rule) or is_how_heard(ans.rule, clean_label(f.get("label") or "")) \
            or f.get("kind") not in _REFRESHED_KINDS or f.get("search") or f.get("multiple"):
        # (never put right by the desk, or held with others: the profile's answer among what it shows, or nothing said)
        if choose_option(given, held, major=major) is not None:
            return True
        return True if len(held) == 1 and is_how_heard(ans.rule, clean_label(f.get("label") or "")) \
            and _says_the_employers_site(held[0], given, job) else None
    if re.fullmatch(r"\+\s?\d{1,3}", held[0].strip()) and same_country(given, "United States"):
        return re.sub(r"\D", "", held[0]) == "1"  # (its dial code alone: a phone's country list, Greenhouse's)
    said = polarity(given)
    if f.get("kind") not in ("text", "textarea") and norm(held[0]) in ("yes", "no") and said is not None:
        return polarity(held[0]) == said  # (a bare yes, for "Yes, for any employer")
    if _differs(f, prof, job, file_inputs, blocks) is not None:
        return False
    # what _differs leaves alone though it isn't the same: a remembered answer given to other words, words of their own
    if str(ans.rule).startswith("answers[") and f.get("kind") in ("text", "textarea"):
        return True if said is not None and polarity(held[0]) == said else None
    return True if not str(ans.rule).startswith("answers[") or _saved_for(f, ans, prof) \
        or choose_option(given, held, major=major) is not None else None


_DOCUMENT_RULES = {"documents.resume": "resume", "documents.cover_letter": "cover_letter"}


def kept_documents(fields: list[dict], prof: Profile, job: dict | None) -> list[dict]:
    """The resume and cover letter boxes that show a file, where this job's folder has one tailored for it
    (tailored_document): a file kept from before, unless the desk put it there itself (Applier._replace_kept says).
    Workday keeps an account's last resume in My Experience's "Resume/CV" upload (NXP's, the weekly probe of Oct 2026),
    and the form reader reads that box as the kept file's name (or as "uploaded"), so plan_autofill left it as it was
    and the employer got the old resume, not the one made for the job. A file of the tailored one's name is no sign it's
    that one: every tailored resume is named <First>_<Last>_Resume.pdf (render_document), so the last application's at
    the same employer has this one's name too. Each {"id", "kind" ("resume" or "cover_letter"), "where" (the box's own
    name, for the person), "shown" (the names of the files it shows, none where it shows only that a file is there),
    "tailored" (the file's path), "unsure"}: unsure where which file is the old one there isn't sure (it shows several,
    or the box is for a resume and a cover letter both). Only a box whose own words (its label, else its section) name
    that document, and that resolve_field fills with it: never one for another document as well (a transcript, a
    certificate), an unnamed page's one upload, nor one that reads the resume to fill the form in. With no tailored file
    for the job, none: a kept file stays as it is (the profile's resume too)."""
    fields = _with_context(_with_rows([f for f in fields if not f.get("aside")], prof))
    file_inputs = sum(1 for f in fields if f.get("kind") == "file")
    out: list[dict] = []
    for f in fields:
        if f.get("kind") != "file" or f.get("disabled") or is_empty_value(f.get("value")):
            continue
        ans = resolve_field(f, prof, job, file_inputs)
        kind = _DOCUMENT_RULES.get(ans.rule) if ans is not None and ans.value != SKIP else None
        tailored = tailored_document(job or {}, kind) if kind else None
        if kind is None or not tailored:
            continue
        label, section = clean_label(f.get("label") or ""), clean_label(f.get("section") or "")
        if _OTHER_DOCUMENT.search(norm(f"{label} {section}")):
            continue
        # (the words that name a document: the box's label, else its section, as Workday's "Upload a file" under
        # "Resume/CV")
        own = next((w for w in (label, section) if re.search(r"resume|cv|curriculum|cover", norm(w))), "")
        resume, cover = bool(re.search(r"resume|cv|curriculum", norm(own))), "cover" in norm(own)
        if not (cover if kind == "cover_letter" else resume):
            continue
        said = str(f.get("value")).strip()
        # (what the form reader read: the files' names, joined, or "uploaded" where the page names none)
        shown = [] if said.lower() == "uploaded" else [s.strip() for s in said.split(", ") if s.strip()]
        out.append({"id": f["id"], "kind": kind, "where": own, "shown": shown, "tailored": tailored,
                    "unsure": len(shown) > 1 or (resume and cover)})
    return out


def plan_autofill(fields: list[dict], prof: Profile, job: dict | None = None, overwrite: bool = False,
                  redo: set[str] | None = None, presets_done: set[str] | None = None, refresh: bool = False,
                  keep: set[str] | None = None, answered: set[str] | None = None,
                  may_decline: bool = True, asked_apart: dict[str, Any] | None = None) -> dict[str, Any]:
    """Split fields into ones we can fill and ones that need a decision. Not a sign-up's boxes
    beside the application (a talent community's email and consent: the form reader's aside).
    `refresh`: boxes that show an answer already (a saved draft's, given on an earlier visit) get the
    profile's where it differs (_differs), marked "refreshed"; never those in `keep` (the person's own).
    `answered`: the keys (question_key, placed_key) of questions the person answered for this application or was
    asked on its card: the desk's own No to a sign-up (declinable_sign_up) never goes to one. `may_decline` False: it
    goes to none (a path that can't say so in the job's log). `asked_apart`: the questions this application's cards
    asked whose answers were remembered, with the boxes asked (not_asked)."""
    fields = with_schools(_with_context(_with_rows([f for f in fields if not f.get("aside")], prof)))
    fields = [{**f, "unasked": True} if not_asked(f, asked_apart) else f for f in fields]
    fields = with_address(fields, prof, {f["id"] for f in fields} if overwrite else redo or ())
    file_inputs = sum(1 for f in fields if f.get("kind") == "file")
    to_fill: list[dict] = []
    needs_input: list[dict] = []
    already: list[str] = []
    judged: list[str] = []  # lists on the site's first choice, filled or left as they are (site_default)
    presets: dict[str, str] = {}  # country lists looked at once (preset_country): id -> preset_key
    blocks: set[str] | None = None  # (with refresh: the entries' blocks that are theirs, _entry_blocks, read once)
    for f in fields:
        # a read-only text box can't be typed in, but a read-only dropdown is a pick-only
        # menu (Infineon's "Preferred location"): it still takes a choice
        # (nor one that would sign an agreement that gives up a right: the person's, review_check.signs_away)
        if f.get("disabled") or f.get("signs") or f.get("readonly") and f.get("kind") not in _CHOICE_KINDS:
            continue
        if f.get("echo") and _person_answered(f, answered):
            already.append(f["id"])
            continue
        planned = _plan_field(f, fields, prof, job, overwrite, redo, presets_done, refresh, keep, file_inputs, blocks,
                              may_decline and not _person_answered(f, answered))
        blocks = planned.blocks
        if planned.preset is not None:
            presets[f["id"]] = planned.preset
        if planned.fill is not None:
            to_fill.append(planned.fill)
        if planned.ask is not None:
            needs_input.append(planned.ask)
        if planned.already:
            already.append(f["id"])
        if planned.judged:
            judged.append(f["id"])
    _graduation_of_the_school_given(fields, to_fill, needs_input, prof, job, file_inputs)
    _title_beside_its_company(fields, to_fill, needs_input, prof)
    _phone_of_another_kind(fields, to_fill, needs_input, prof, job, file_inputs)
    _declined_by_box(fields, to_fill, needs_input)
    _none_above(fields, to_fill, needs_input)
    _na_after_a_no(fields, to_fill, needs_input, prof, job, file_inputs)
    needs_input.sort(key=lambda f: not f.get("required"))
    # (and the boxes it leaves empty on purpose, neither filled nor asked: a current job's end date, a box that reads
    # the resume beside the one that attaches it; the desk's check for required boxes left empty passes them by)
    seen = {f.get("id") for f in to_fill + needs_input} | set(already)
    skipped = [f["id"] for f in fields if f.get("id") not in seen and not f.get("disabled")
               and not (f.get("readonly") and f.get("kind") not in _CHOICE_KINDS)]
    return {"to_fill": to_fill, "needs_input": needs_input, "already_filled": already,
            **({"judged": judged} if judged else {}), **({"presets": presets} if presets else {}),
            **({"skipped": skipped} if skipped else {})}


# A follow-up's own words for what to enter where the answer above is No: 'If no, please enter "N/A".'
_IF_NO_ENTER = re.compile(
    r"\bif (?:no|not|the answer is no|you answered no)\b\s*,?\s*(?:please )?(?:enter|put|type|write|indicate|state)"
    r"\s+[\"'\u201c\u2018]?\s*(?:n\s*/\s*a\b|not applicable\b)", re.I)


# What a sentence of a bare follow-up begins with, and all that its sentence for a No may say
_IF_NOT = re.compile(r"if (?:no|not|the answer is no|you answered no)\b", re.I)
_IF_SENTENCE = re.compile(r"if (?:yes|so|no|not|the answer is (?:yes|no)|you answered (?:yes|no))\b", re.I)
_NA_ALONE = re.compile(_IF_NO_ENTER.pattern
                       + r"[\s\"'\u201d\u2019)]*(?:(?:here|in (?:this|the) (?:box|field|space))\s*)?", re.I)
# What no "N/A" of the desk's is typed under: words that sign, waive or agree
_NEVER_NA = re.compile(r"\bsign(?:s|ed|ing|ature)?\b|\binitials?\b|waiv|arbitrat|\bagree|consent|acknowledg|"
                       r"\bcertif|\battest", re.I)


# A follow-up to more than the question right above it, whose No may not be the whole answer ("If you answered yes to
# either question above"; "If yes to question 1")
_OTHER_QUESTIONS = re.compile(
    r"\b(?:either|any|all|both|each|one or more) (?:of )?(?:the |these |those )?"
    r"(?:\w+ )?(?:questions?|above|previous|preceding|following|items?)\b"
    r"|\b(?:questions|items)\b|\b(?:question|item|number|no\.|#)\s*#?\d", re.I)


def _asks_nothing_of_its_own(f: dict) -> bool:
    """Is this box a bare follow-up: every sentence of its words one of "If yes, ..." or "If no, ..." (the No's saying
    only what to enter), none a question or instruction of its own, none about other questions than the one above, and
    none that signs, waives, agrees or asks an ID number?"""
    words = " ".join(clean_label(str(f.get(k) or "")) for k in ("label", "sublabel")).strip()
    if (_OTHER_QUESTIONS.search(words) or _NEVER_NA.search(words)
            or _ID_NUMBER.search(words) or _asks_an_id(words) or _never_for_them(words)):
        return False
    said = [s for part in re.split(r"[.?!;]+", words) if (s := part.strip(" *\"'\u201c\u201d\u2018\u2019()"))]
    return bool(said) and all(_IF_SENTENCE.match(s) and (not _IF_NOT.match(s) or _NA_ALONE.fullmatch(s))
                              for s in said)


def _na_after_a_no(fields: list[dict], to_fill: list[dict], needs_input: list[dict], prof: Profile,
                   job: dict | None, file_inputs: int) -> None:
    """A bare follow-up that says itself what to enter for No ("If yes, ... If no, please enter N/A"), with no answer
    of its own planned, directly under a question answered No from the profile or the person, in its section: "N/A"
    (_asks_nothing_of_its_own). Never where the No is the desk's own (a sign-up's)."""
    filled = {x["id"]: x for x in to_fill}
    # (a signature box that also says what to enter for a No is the person's: neither their name nor "N/A")
    for f in fields:
        if (put := filled.get(f["id"])) is not None and put.get("rule") == "signature" \
                and _IF_NO_ENTER.search(f"{f.get('label') or ''} {f.get('sublabel') or ''}"):
            to_fill.remove(put)
            needs_input.append(_asked(f))
    filled = {x["id"]: x for x in to_fill}
    for above, f in zip(fields, fields[1:]):
        if f.get("kind") not in ("text", "textarea") or f.get("disabled") or f.get("readonly") or f.get("signs") \
                or not is_empty_value(f.get("value")) \
                or f["id"] in filled or above.get("section") != f.get("section") \
                or not _IF_NO_ENTER.search(f"{f.get('label') or ''} {f.get('sublabel') or ''}") \
                or not _asks_nothing_of_its_own(f):
            continue
        if (put := filled.get(above["id"])) is not None:
            if put.get("rule") == SIGN_UP_DECLINED or polarity(put.get("value")) is not False:
                continue
        else:  # (on the page already: a No the profile, or the person, would give it)
            ans = resolve_field(above, prof, job, file_inputs)
            if polarity(above.get("value")) is not False or ans is None or polarity(ans.value) is not False:
                continue
        needs_input[:] = [x for x in needs_input if x.get("id") != f["id"]]
        to_fill.append({"id": f["id"], "label": f.get("label", ""), "value": "N/A", "rule": "not_applicable"})


class _Planned(NamedTuple):
    """A box's place in plan_autofill's plan: its entry in `fill` (to_fill) or `ask` (needs_input), or `already`
    (left as it shows); `judged` where it's on the site's first choice (filled or left); its country list's `preset`
    key where that was looked at (preset_country); and the entries' `blocks` (_entry_blocks), once read."""
    preset: str | None
    blocks: set[str] | None
    fill: dict | None = None
    ask: dict | None = None
    already: bool = False
    judged: bool = False


def _plan_field(f: dict, fields: list[dict], prof: Profile, job: dict | None, overwrite: bool, redo: set[str] | None,
                presets_done: set[str] | None, refresh: bool, keep: set[str] | None, file_inputs: int,
                blocks: set[str] | None, may_decline: bool = True) -> _Planned:
    """One box of plan_autofill's `fields` (its arguments as plan_autofill's; `blocks`: _entry_blocks, None until
    read)."""
    unset = unset_choice(f)
    # `redo`: lists the page marks invalid on a choice it made itself, which the desk may answer again (Northrop's
    # Eightfold phone "Country code" on Mexico, live run 13, Oct 2026: the review step's, once a job), and text
    # boxes it says are wrong showing what it wrote itself (EMD's resume parse's phone, live run 41, Oct 12)
    rejected = (f["id"] in (redo or set()) and f.get("kind") in ("select", "listbox", "combobox", "radio_group", "text")
                and not is_empty_value(f.get("value")))
    has_value = not is_empty_value(f.get("value")) and not unset and not rejected
    preset = has_value and not overwrite and preset_country(f, prof, presets_done or frozenset())
    key = preset_key(f) if preset else None
    defaulted = has_value and (site_default(f) or preset)
    if has_value and not overwrite and not defaulted:
        if refresh and blocks is None:
            blocks = _entry_blocks(fields, prof, job, file_inputs)
        stale = _differs(f, prof, job, file_inputs, blocks or set()) if refresh and f["id"] not in (keep or set()) \
            else None
        if stale is not None:
            return _Planned(key, blocks, fill={"id": f["id"], "label": f.get("label", ""), "value": stale.value,
                                               "rule": stale.rule, "refreshed": True,
                                               **({"again": True} if f.get("role") == "spinbutton" else {})})
        return _Planned(key, blocks, already=True)
    missed: list[Answer] = []
    # (a list on its own "Not Specified" first choice: answered from the others, never that placeholder again;
    # one read with a placeholder alone, "No Selection", hasn't shown its entries yet (SuccessFactors fetches
    # them on the first open: Edwards Vacuum's veteran list, run 107), so the answer goes to the fill, which
    # waits for them: never "not one of its choices" of a list that has shown none)
    options = f.get("options") or []
    if unset and options and norm(options[0]) == norm(f.get("value")):
        options = options[1:]
    if options and all(is_empty_value(o) for o in options):
        options = []
    ans = resolve_field({**f, "options": options}, prof, job, file_inputs, unmatched=missed)
    if ans is None and not missed and may_decline and (no := declinable_sign_up({**f, "options": options}, prof)):
        ans = Answer(no, SIGN_UP_DECLINED)  # (a sign-up the site won't go on without an answer to: the desk's No)
    # (nor is the choice a list opens on left as it is where the person answered the same words for another row: asked)
    if defaulted and not overwrite and (ans is None and not missed and not f.get("unasked") or ans is not None and (
            ans.value == SKIP or choose_option(str(ans.value), [str(f.get("value"))], exact_only=True) is not None
            or preset and same_country(ans.value, f.get("value"),
                                       dial=(dial := "code" in norm(clean_label(f.get("label") or ""))))
            or preset and dial and same_country(_phone_code(prof, job or {}), f.get("value"), dial=True))):
        # (a dial code's list by the profile's own code, not the entry its address's country picked from the list's
        # choices: a +52 number with a US address keeps Mexico (+52), the re-check of 0.3.196)
        # (the site's first choice, where the profile says nothing else, or says the same: left as it is; the same
        # word for word, as "Bachelor's Degree" isn't an "Associate's Degree" a list opens on: the review)
        return _Planned(key, blocks, already=True, judged=True)
    if unset and not overwrite and ans is not None and is_eeo_rule(ans.rule) and not f.get("required"):
        # an optional self-identification list on its "Not Specified" stays as it is (the person may have
        # chosen it); a required one is answered (Kforce's "Birth Assigned Gender", live run 13)
        return _Planned(key, blocks, already=True)
    # (a date's part showing the answer is typed again all the same: the page lost what was typed, and keeps only
    # what's shown: Entegris' Workday Self Identify Date, run 54)
    if rejected and not overwrite and (ans is None or ans.value == SKIP or is_eeo_rule(ans.rule)
                                       or (str(ans.value).strip() == str(f.get("value")).strip()
                                           and f.get("role") != "spinbutton"
                                           if f.get("kind") == "text"
                                           else choose_option(str(ans.value), [str(f.get("value"))],
                                                              major=degree_major(ans.rule, prof)) is not None)):
        return _Planned(key, blocks, already=True)  # (nothing else to give it, or the same answer: left to the person)
    if f.get("echo") and (ans is None or ans.value == SKIP):
        # (the row's employer where something else is asked, and the profile has no answer for it: emptied, and asked
        # where it's required)
        return _Planned(key, blocks, fill={"id": f["id"], "label": f.get("label", ""), "value": "",
                                           "rule": "row.echo"},
                        ask=_asked(f) if f.get("required") else None)
    if ans is not None and ans.value == SKIP:
        return _Planned(key, blocks)
    if ans is not None:
        return _Planned(key, blocks, fill={"id": f["id"], "label": f.get("label", ""), "value": ans.value,
                                           "rule": ans.rule}, judged=bool(defaulted))
    if f.get("kind") != "password":
        # with the profile's answer the choices don't have (Qorvo's veteran list has no "I
        # don't wish to answer"), so the desk can say why it's empty
        # (a list on its "Not Specified" first choice is asked about without it: that choice is the empty one,
        # and an answer of it was taken for none and asked again, Kforce's Birth Assigned Gender, live run 24)
        asked = _asked({**f, "options": (f.get("options") or [])[1:]} if unset else f)
        # (a list on the site's first choice is never left empty: what it shows goes out, so it's asked as
        # required, optional or not: the review)
        return _Planned(key, blocks, ask={**asked, **({"unmatched": str(missed[0].value)} if missed else {}),
                                          **({"required": True} if defaulted else {}),
                                          **_id_flags(f, prof, job, bool(defaulted))})
    return _Planned(key, blocks)


def _id_flags(f: dict, prof: Profile, job: dict | None, defaulted: bool) -> dict[str, bool]:
    """A question the profile doesn't answer that asks the person's ID at this employer (employer_id_box): "own_id"
    where its words name this employer's own ID (id_names_this_employer: an answer to it is remembered for this employer
    alone), else "id_unsure" (they may name another organization's: an answer is for this application only); and,
    where it's optional, "employer_id" (it's theirs to give, so it's asked: the owner's call, Oct 21, "If something
    asks for your WWID I'd like it to ask") unless the profile says they never worked here and has no employer that
    may be this one (a question's "or any of its subsidiaries" alone is no reason to ask), or "left_here" where they
    left it empty at this employer before (_left_at_employer)."""
    if employer_id_box(f, job, prof) is not True:
        return {}
    sure = id_names_this_employer(f, job)
    flags = {"own_id": True} if sure else {"id_unsure": True}
    if f.get("required") or defaulted:
        return flags
    if sure and _left_at_employer(prof, f, job):
        return {**flags, "left_here": True}
    if _worked_here(prof, job or {}) == "No":
        return flags
    return {**flags, "employer_id": True}


def _phone_of_another_kind(fields: list[dict], to_fill: list[dict], needs_input: list[dict], prof: Profile,
                           job: dict | None, file_inputs: int) -> None:
    """A form with no phone box of the profile's kind and no plain one, whose boxes name other kinds ("Home
    Phone" alone, for a mobile): where only one of them is there, or only one is required, that's where
    the form wants the number, so it's filled, as before boxes had kinds. Only a box the profile would
    fill but for its kind (never a reference's, nor one that signs the person up for texts)."""
    if not any(t["rule"] == "phone" for t in to_fill) and prof.get("personal.phone"):
        def kind_only(f: dict) -> bool:
            kind = _phone_box_kind(norm(clean_label(f.get("label") or "")))
            if f.get("kind") != "text" or kind is None:
                return False
            as_kind = Profile({**prof.data, "personal": {**(prof.get("personal") or {}), "phone_type": kind}})
            got = resolve_field(f, as_kind, job or {}, file_inputs)
            return got is not None and got.rule == "phone"
        waiting = {q.get("id") for q in needs_input}
        boxes = [f for f in fields if f.get("id") in waiting and kind_only(f)]
        required = [f for f in boxes if f.get("required")]
        chosen = boxes[0] if len(boxes) == 1 else required[0] if len(required) == 1 else None
        if chosen is not None:
            needs_input[:] = [q for q in needs_input if q.get("id") != chosen["id"]]
            to_fill.append({"id": chosen["id"], "label": chosen.get("label", ""),
                            "value": _phone(prof, job or {}, norm(clean_label(chosen.get("label") or ""))),
                            "rule": "phone"})


def _declined_by_box(fields: list[dict], to_fill: list[dict], needs_input: list[dict]) -> None:
    """A question whose own "I decline to say" box is ticked (or being ticked) for a profile that declines it is
    answered by that box (Nikon's UKG Pro: "Gender" with "I decline to say Gender" beneath it)."""
    def declined_by(f: dict) -> str | None:
        got = _DECLINE_BOX.match(clean_label(f.get("label") or ""))
        return norm(clean_label(got.group(1))) if got else None
    ticking = {f["id"] for f in fields if f.get("kind") == "checkbox" and f.get("value") is True} \
        | {t["id"] for t in to_fill if t["value"] is True and t["rule"] in _EEO_RULES}
    declined = {d for f in fields if f.get("id") in ticking and (d := declined_by(f))}
    if declined:
        needs_input[:] = [q for q in needs_input if norm(clean_label(q.get("label") or "")) not in declined]


# The Venetian's own instruction on the boxes under its relatives question
_NONE_IF_NO = re.compile(r"\(\s*if you selected no above,\s*please (?:enter|select) n/a here\s*\)\s*\*?\s*$", re.I)


def _none_above(fields: list[dict], to_fill: list[dict], needs_input: list[dict]) -> None:
    """A required, empty text box that says "(If you selected No above, please enter N/A here)" gets that N/A, where the
    nearest field above that isn't such a box is a plain Yes or No list of the same section, standing at No or about to
    be filled with it."""
    given = {t["id"]: t["value"] for t in to_fill}
    above: dict = {}
    for f in fields:
        if not _NONE_IF_NO.search(f.get("label") or ""):
            above = f
            continue
        options = {norm(o) for o in above.get("options") or [] if not is_empty_value(o)}
        empty = is_empty_value(f.get("value")) and f.get("id") not in given
        plain = above.get("kind") in _YES_NO_KINDS and options == {"yes", "no"}
        if (f.get("kind") == "text" and f.get("required") and empty and plain
                and norm(given.get(above.get("id"), above.get("value"))) == "no"
                and norm(above.get("section")) == norm(f.get("section"))):
            needs_input[:] = [q for q in needs_input if q.get("id") != f["id"]]
            to_fill.append({"id": f["id"], "label": f.get("label", ""), "value": "N/A", "rule": "none_above"})


def _asked(f: dict) -> dict:
    # (and a date's part's role: the desk's card asks one for its own box, "spinbutton"; a file box drawn nowhere,
    # "unseen", that the desk never stops for. And what tells one box of several with the same words from another,
    # "twin" and "row_text": without them the card asked "Type*" three times over, and no answer given there ever
    # found its box again)
    return asked_with(f, ("id", "kind", "label", "section", "sublabel", "required", "options", "role", "unseen",
                          "twin", "row_text", "skill_row", "site_adds", "around", "above", "school_shown", *TAKES,
                          *(("heading", "named_by") if f.get("phenom") else ())))


_SCHOOL_FROM_ENTRY = re.compile(r"education_history\[(\d+)\]\.school")


def is_school_rule(rule: str) -> bool:
    """A School box filled from the profile: an education entry's, or the one school's."""
    return bool(_SCHOOL_FROM_ENTRY.fullmatch(rule or "")) or rule == "school"
# a box about another credential than the school given: its own year, education.graduation_year
_OTHER_CREDENTIAL = re.compile(r"\b(high school|ged|diploma|secondary)\b")


_BARE_TITLE = re.compile(r"(job |position |work )?title|position|role")
_COMPANY_BOX = re.compile(r"company( name)?|employer( name)?|organi[sz]ation( name)?")


def _title_beside_its_company(fields: list[dict], to_fill: list[dict], needs_input: list[dict],
                              prof: Profile) -> None:
    """A bare "Job Title" with no numbered block around it, beside a Company box that holds one of
    the profile's employers: that job's title. Cornerstone's resume reader (Linde's, Matheson's,
    live check Oct 11) adds an experience row with the company filled in and its title empty, under
    a heading the form reader doesn't tie to the boxes. Never when the company is none of the
    profile's, or two of its jobs were there."""
    asked = {q.get("id") for q in needs_input}
    planned = {t["id"]: t["value"] for t in to_fill}
    entries = [e for e in _listed(prof.get("work_history")) if isinstance(e, dict)]
    for i, f in enumerate(fields):
        if f.get("id") not in asked or f.get("kind") != "text":
            continue
        titles, employers = (_A_JOBS_TITLE, _AN_EMPLOYERS_NAME) if f.get("phenom") else (_BARE_TITLE, _COMPANY_BOX)
        if f.get("whose") or not titles.fullmatch(norm(clean_label(f.get("label") or ""))):
            continue  # (a row, by its dates, of another job than the profile's there)
        around = fields[max(0, i - 4):i + 5]
        if any(_SOMEONE_ELSE.search(norm(f"{g.get('section') or ''} {clean_label(g.get('label') or '')}"))
               for g in around):
            continue  # a reference's or a supervisor's row: their position, not the person's
        near = [g for g in fields[max(0, i - 2):i] + fields[i + 1:i + 3]
                if employers.fullmatch(norm(clean_label(g.get("label") or "")))]
        if len(near) != 1:
            continue
        company = norm(planned.get(near[0]["id"], near[0].get("value")))
        if any(str(g.get("row_key") or "").startswith("block ") and norm(g.get("whose")) == company for g in around):
            continue  # (nor one by itself whose dates say so: _beside_employers)
        jobs = [e for e in entries if company and _same_employer(norm(e.get("company")), company)]
        title = str(jobs[0].get("title") or "").strip() if len(jobs) == 1 else ""
        if title:
            needs_input[:] = [q for q in needs_input if q.get("id") != f["id"]]
            to_fill.append({"id": f["id"], "label": f.get("label", ""), "value": title, "rule": "work_title"})


def _graduation_of_the_school_given(fields: list[dict], to_fill: list[dict], needs_input: list[dict], prof: Profile,
                                    job: dict | None, file_inputs: int) -> None:
    """A form's School and Graduation Year came from two places: the school from an education
    entry (or, with no education.school, the first one), the year from education.graduation_year,
    which may be a diploma's or a GED's. Beside a college the person didn't finish they said
    the person graduated from it. Whatever the layout, the year follows the school the form
    was given: that school's own year when it was finished, else the person's to give."""
    entry = None
    for item in to_fill:
        if m := _SCHOOL_FROM_ENTRY.fullmatch(item["rule"]):
            entry = int(m.group(1))
        elif item["rule"] == "school" and not prof.get("education.school"):
            entry = 1  # _edu("school") falls back to the first entry
        if entry:
            break
    if not entry:
        return
    by_id = {f["id"]: f for f in fields}
    for item in [i for i in to_fill if i["rule"] == "grad_year"]:
        f = by_id[item["id"]]
        if _OTHER_CREDENTIAL.search(norm(clean_label(f.get("label") or ""))):
            continue
        ans = resolve_field({**f, "section": f"Education {entry}"}, prof, job, file_inputs)
        if ans is None or ans.value == SKIP:
            to_fill.remove(item)
            needs_input.append(_asked(f))
        else:
            item["value"], item["rule"] = ans.value, ans.rule

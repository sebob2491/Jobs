"""The pay the desk puts on an application where the person chose "The fair pay for each job" on the desired-pay common
question (their own choice, kept as that question's answer; nothing here runs without it): the middle of the range the
job's own posting gives, or its one figure.

Only from a pay that was read for sure (pay.py's `sure`) and has its low end ("up to $30" alone says nothing), for a
posting that speaks of no tips or commission and isn't tipped work; in the posting's own unit, or hour and year turned
into one another by 2,080 hours where the box names the other. Never under the least the person would take, nor under
the lowest wage the law allows where the job is. Anything else gives None: the desk does as it would without this (the
profile's own figure, or the question is the person's).

Which questions it may answer is a whole-question grammar (asked): the pay wanted, and not a word more. A current or
past pay, the least or the most, overtime, a bonus, a shift's or another job's pay never fit it."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, NamedTuple

from . import pay

# The answer kept for the desired-pay common question (question_bank.yaml's desired_pay): these words, alone or with
# the least the person would take ("..., never less than $18 per hour")
CHOICE = "The fair pay for each job"
BANK_ID = "desired_pay"
_CHOSEN = re.compile(rf"\s*{CHOICE}\b(?P<rest>.*)", re.I | re.S)
_LEAST = re.compile(r"\s*,?\s*never (?:less than|under)\s+(?P<least>\S.*?)\s*\.?\s*", re.I | re.S)
_RULE = "fair_pay"
_HOURS = 2080

_UNIT = r"(?:(?:(?:per|an|a|by the) )?(?:hour|hr|year|yr|annum)|hourly|yearly|annual|annually)"
_KIND = r"(?:base|starting|fixed|hourly|annual|yearly)"
_ONE = (rf"(?:(?:{_KIND}(?: or {_KIND})? )*(?:pay rate|rate of pay|wage rate|pay|salary|compensation|wages?)|"
        r"(?:(?:annual|yearly|salary) or )?hourly rate)")
_PAY = rf"{_ONE}(?: (?:or|and) {_ONE})?"
_WANTED = r"(?:desired|expected|target|preferred|requested|anticipated)"
_LEAD = (r"(?:(?:please )?(?:enter|provide|state|list|indicate|include|specify|share) |please |"
         r"what (?:is|are|s) |whats )?(?:(?:your|the) )?")
_TAIL = (rf"(?: (?:range|{_UNIT}(?: or {_UNIT})?|(?:in )?(?:usd|u s dollars|us dollars|dollars)|optional|required|"
         r"(?:for|in) (?:this|the) (?:position|role|job|opportunity)))*")
_ASKED = re.compile(
    rf"(?:this is an? (?:hourly|salaried) (?:position|role|job) )?(?:"
    rf"{_LEAD}{_WANTED} {_PAY}(?: expectations?| requirements?)?"
    rf"|{_LEAD}{_PAY} (?:desired|expected|requested|expectations?|requirements?)"
    rf"|what {_PAY}(?: range)? (?:are you|would you be) (?:looking for|seeking|expecting|hoping for|requesting)"
    rf"){_TAIL}")
_HOURLY = re.compile(r"\b(?:hour|hr|hourly)\b")
_YEARLY = re.compile(r"\b(?:year|yr|yearly|annum|annual|annually)\b")
# ("salary/hourly rate", "hourly rate or salary": a salary is the year's there)
_SALARY_OR_HOURLY = re.compile(r"\bsalary or (?:\w+ )?hourly\b|"
                               r"\bhourly (?:rate|pay|wage|pay rate) or (?:\w+ )?salary\b")
# Words beside the box or over it that make it about another pay, or another unit
_ANOTHER_PAY = re.compile(
    r"\b(?:min|minimum|least|lowest|max|maximum|most|highest|floor|current|currently|present|presently|last|previous|"
    r"previously|prior|past|former|history|earned|overtime|bonus\w*|commissions?|tips?|gratuit\w*|differential|stipend|"
    r"allowance|months?|monthly|weeks?|weekly|bi ?weekly|days?|daily|spouse|references?)\b")
# A posting that says its figure may count more than the wage ("$18-$35/hr including tips", "base plus commission"); not
# the Equal Employment Opportunity Commission
_NOT_ALL_WAGE = re.compile(r"(?i)(?<!safety )\btips?\b(?! (?:to|for|on)\b)|\btipped\b|\bgratuit(?:y|ies)\b|"
                           r"(?<!opportunity )(?<!labor )\bcommission(?:s|ed)?\b|\bOTE\b|\bon[- ]target earnings\b|"
                           r"\bpiece[- ]rate\b")
_TIPPED_WORK = re.compile(
    r"(?i)\b(?:servers?(?! (?:\w+ )?(?:administrat\w*|engineer\w*|technician\w*|support|operations|hardware))|waiters?|"
    r"waitress(?:es)?|bartenders?|barbacks?|bussers?|food runners?|baristas?|valets?|dealers?|"
    r"bell(?:man|person|hop)s?)\b")


class Floor(NamedTuple):
    """The lowest hourly wage the law allows, by state, and in a town with its own."""
    year: int
    states: dict[str, float]
    towns: dict[str, float]


# The states the employer lists are in. Arizona's and its towns' rise each January 1: change them with `year`. Where
# this is a year or more behind, each year adds _RISE, so a figure is asked sooner than put under the law's
FLOOR = Floor(2026, {"AZ": 15.15, "NV": 12.00}, {"flagstaff": 18.35, "tucson": 15.45})
_RISE = 1.04
# Anywhere else, or where the place can't be told: more than any town's in the country, so a lower pay is asked
ELSEWHERE = 25.0
_STATES = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
           "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
           "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
           "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
           "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
           "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC",
           "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
           "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX",
           "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
           "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC"}
_NAMES = re.compile(rf"(?i)\b(?:{'|'.join(sorted(_STATES, key=len, reverse=True))})\b")
_CODES = re.compile(rf"\b(?:{'|'.join(sorted(set(_STATES.values())))})\b")
# (several places said without naming them, or none: "Remote", "Multiple Locations", "3 locations")
_NO_ONE_PLACE = re.compile(r"(?i)\b(?:remote|multiple|various|nationwide|anywhere|locations)\b")


def chosen(answer: Any) -> bool:
    """Is a kept answer this choice, whatever follows it? Such an answer is never typed into a box."""
    return isinstance(answer, str) and _CHOSEN.match(answer) is not None


def _least_said(answer: str) -> pay.Pay | None:
    m = _CHOSEN.match(answer)
    said = _LEAST.fullmatch(m["rest"]) if m else None
    found = pay.parse_pay(said["least"], whole=True) if said else None
    return found if found is not None and found.min is not None and found.period in ("hour", "year") else None


def kept_as(answer: str) -> str:
    """The choice as it is kept, from what the card or Claude's tool sent; a ValueError where the least doesn't read."""
    m = _CHOSEN.match(answer)
    if m is None or not m["rest"].strip(" .,"):
        return CHOICE if m else answer
    least = _least_said(answer)
    if least is None or least.min is None:
        raise ValueError('Write the least you would take with its unit, such as "$18 per hour" or "$45,000 per year".')
    return f"{CHOICE}, never less than {_written(least.min, least.period)}"


def asked(label: str, beside: str = "") -> str | None:
    """Does a box ask for the pay wanted, and in which unit: "hour", "year", "either" (it names both), "" (it names
    none); None for any other question. Both normalised (autofill.norm): `label` the whole question, `beside` what
    stands over and next to the box."""
    if not _ASKED.fullmatch(label) or _ANOTHER_PAY.search(beside):
        return None
    units = {name for name, words in (("hour", _HOURLY), ("year", _YEARLY)) if words.search(label)}
    if _SALARY_OR_HOURLY.search(label):
        units.add("year")
    near = {name for name, words in (("hour", _HOURLY), ("year", _YEARLY)) if words.search(beside)}
    if units and near and units != near:
        return None  # (the two don't agree on the unit)
    units = units or near
    return "either" if len(units) == 2 else next(iter(units), "")


def lowest_wage(location: Any, today: date | None = None) -> float:
    """The hourly wage no figure may be under where the job is: the highest of the places it names."""
    said = str(location or "")
    # (a town or a county under a state's name: "Nevada, MO" names both, and the one not in the table decides)
    states = {_STATES[m.lower()] for m in _NAMES.findall(said)} | set(_CODES.findall(said))
    if not states or not states <= set(FLOOR.states) or _NO_ONE_PLACE.search(said):
        return ELSEWHERE
    wages = [FLOOR.states[s] for s in states] + [w for t, w in FLOOR.towns.items() if t in said.lower()]
    return max(wages) * _RISE ** max(0, (today or date.today()).year - FLOOR.year)


def _in(value: float, period: str, unit: str) -> float:
    if period == unit:
        return value
    return value * _HOURS if unit == "year" else value / _HOURS


def _number(value: float, unit: str) -> str:
    if unit == "year" or round(value, 2) == int(value):
        return f"{round(value)}"
    return f"{value:.2f}"


def _written(value: float, unit: str) -> str:
    """"$22.50 per hour", "$65,000 per year"."""
    return f"{_dollars(value, unit)} per {unit}"


def _dollars(value: float, unit: str) -> str:
    whole, _, cents = _number(value, unit).partition(".")
    return f"${int(whole):,}{'.' + cents if cents else ''}"


def figure(job: dict[str, Any], unit: str, *, kept: str, hourly: float | None, yearly: float | None,
           span: bool = False, number: bool = False, salary: bool = False,
           today: date | None = None) -> tuple[str, str] | None:
    """What goes in the box, and the rule it came by (its `said` is for the person), or None.

    `job`: the tracker's row, its description with it (without one, what the posting says of tips isn't known).
    `unit`: asked's. `kept`: the person's kept choice. `hourly`, `yearly`: the lowest pay the profile says they'd take,
    read only where the choice names none. `span`: the box asks for a range. `number`: a box that takes a number alone,
    filled only where its unit is plain: named, or a yearly figure for a `salary`."""
    found = pay.from_fields(job)
    if found is None or not found.sure or found.min is None or found.period not in ("hour", "year") \
            or "description" not in job:
        return None
    if _TIPPED_WORK.search(str(job.get("title") or "")) or _NOT_ALL_WAGE.search(
            f"{job.get('title') or ''}\n{job.get('salary') or ''}\n{job.get('description') or ''}"):
        return None
    low, high, period = found.min, found.max if found.max is not None else found.min, found.period
    if low > high:
        return None
    least = _least_said(kept)
    if least is None and (words := _CHOSEN.match(kept)) and words["rest"].strip(" .,"):
        return None  # (words after the choice that don't read: what they'd take isn't known)
    floor = 0.0
    if least is not None and least.min is not None:
        floor = _in(least.min, least.period, period)
    else:
        mine, other = (hourly, yearly) if period == "hour" else (yearly, hourly)
        if mine is not None:
            floor = mine
        elif other is not None:
            floor = _in(other, "year" if period == "hour" else "hour", period)
    if floor > high:
        return None  # (it pays less than they'd take: theirs to say)
    law = _in(lowest_wage(job.get("location"), today), "hour", period)
    middle = (low + high) / 2
    value, bottom = max(middle, floor), max(low, floor)
    if value < law or span and bottom < law:
        return None
    if number and (span or unit == "either" or not unit and not (salary and period == "year")):
        return None
    to = unit if unit in ("hour", "year") else period
    how = f"the posting's own pay, {_dollars(low, period)}" if low == high else \
        f"the {'range' if span else 'middle'} of the posting's pay, {_dollars(low, period)} to {_dollars(high, period)}"
    if not span and floor > middle or span and floor > low:
        how = f"the least you'd take, within the posting's pay, {_dollars(low, period)} to {_dollars(high, period)}"
    how += f" per {period}" + (f", at {_HOURS:,} hours a year" if to != period else "")
    if number:
        said = _number(_in(value, period, to), to)
    elif span and bottom < high:
        said = f"{_dollars(_in(bottom, period, to), to)} - {_written(_in(high, period, to), to)}"
    else:
        said = _written(_in(value, period, to), to)
    return said, f"{_RULE}[{how}]"


def same(shown: str, given: str) -> bool:
    """Does a box show this figure, or this range, however the site writes it ("27.50", "$27.5/hr"), and no other
    unit?"""
    def read(words: str) -> tuple[list[float], bool, bool]:
        numbers = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", words)]
        return numbers, bool(_HOURLY.search(words.lower())), bool(_YEARLY.search(words.lower()))
    (a, a_hour, a_year), (b, b_hour, b_year) = read(shown), read(given)
    return bool(a) and a == b and not (a_hour and b_year) and not (a_year and b_hour)


def said(rule: str) -> str:
    """Where a figure of this came from, in words, by its rule; "" for another rule."""
    return rule[len(_RULE) + 1:-1] if rule.startswith(f"{_RULE}[") else ""

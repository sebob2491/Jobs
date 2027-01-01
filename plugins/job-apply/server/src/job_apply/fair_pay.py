"""The pay the desk puts on an application where the person chose "The fair pay for each job" on the desired-pay common
question (their own choice, kept as that question's answer; nothing here runs without it): the middle of the range the
job's own posting gives, or its one figure.

Only from a pay that was read for sure (pay.py's `sure`) and has its low end ("up to $30" alone says nothing), for a
posting that speaks of no tips or commission and isn't tipped work; in the posting's own unit, or hour and year turned
into one another by 2,080 hours where the box names the other. Never under the least the person would take, nor under
the lowest wage the law allows where the job is. Anything else gives None: the desk does as it would without this (the
profile's own figure, or the question is the person's).

Only where the posting states one range or figure, under a plain pay label of its own: several (a state's, a level's, a
shift's), a total, or one that counts a bonus is asked. Hour and year are never turned into one another for part-time,
seasonal or temporary work, and a yearly figure of such a posting isn't used.

Which questions it may answer is a whole-question grammar (asked): the pay wanted, and not a word more. A current or
past pay, the least or the most, overtime, a bonus, a shift's or another job's pay never fit it."""

from __future__ import annotations

import math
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
# The only words that may stand beside the box: its unit, dollars, and how to fill it in. Any other ("In thousands",
# "/ mo", "Total", "65") may make it another pay or another unit
_BESIDE = re.compile(
    r"(?:(?:per|an?|by|the|or|and|in|as|your|hour|hr|hourly|year|yr|yearly|annum|annual|annually|usd|us|u|s|dollars?|"
    r"desired|expected|salary|pay|wage|rate|compensation|amount|figure|please|enter|type|numbers?|numeric|digits|only|"
    r"optional|required|this|field|is|0|00|000)(?: |$))*")
# The only headings it may be under, besides the job's title
_WORD = r"(?:application|compensation|salary|pay|wages?|preferences?|expectations?|requirements?)"
_PLAIN_HEADING = re.compile(
    rf"(?:(?:step )?\d+(?: of \d+)? )?(?:(?:your|the|job|employment|desired|expected) )*(?:{_WORD}(?: (?:and )?"
    rf"{_WORD})*(?: (?:form|questions|details|information))?|"
    r"(?:job|position|employment) (?:details|preferences|information)|"
    r"(?:additional|general)(?: application)? (?:questions?|information)|apply(?: now| for this (?:job|position))?)")
# ("The target pay range for this position" is what the employer pays; "your target pay range" is theirs to say)
_THE_EMPLOYERS = re.compile(r"(?=.*\b(?:target|expected|anticipated)\b)"
                            r"(?:.*\brange\b|.*\b(?:for|in) (?:this|the)\b|(?:what|whats) .*\bthe\b)")
# A posting that says its figure may count more than the wage ("$18-$35/hr including tips", "base plus commission"); not
# the Equal Employment Opportunity Commission
_NOT_ALL_WAGE = re.compile(r"(?i)(?<!safety )\btips?\b(?! (?:to|for|on)\b)|\btipped\b|\bgratuit(?:y|ies)\b|"
                           r"(?<!opportunity )(?<!labor )\bcommission(?:s|ed)?\b|\bOTE\b|\bon[- ]target earnings\b|"
                           r"\bpiece[- ]rate\b")
_ADDED = (r"(?:bonus(?:es)?|incentives?|differentials?|overtime|premiums?|stock|equity|rsus?|allowances?|stipends?|"
          r"benefits|profit[- ]sharing)")
_COUNTS_MORE = re.compile(rf"(?i)(?P<before>[^.\n;]*?)\binclu(?:d\w*|sive of)\b[^.\n;]{{0,80}}?\b{_ADDED}\b")
_PAY_SAID = re.compile(r"(?i)\$|\b(?:pay|salary|wages?|compensation|rate|earnings?|range)\b")
_PERKS = re.compile(r"(?i)\b(?:benefits?|perks)\b")
# A label that makes a figure another thing's than this job's wage
_ANOTHER = re.compile(
    r"(?i)\b(?:total|target|ote|earnings?|potential|package|rewards|shifts?|weekends?|nights?|holidays?|sundays?|"
    r"train(?:ing|ee)s?|intern(?:s|ships?)?|apprentices?|overtime|bonus\w*|incentives?|differentials?|premium|"
    r"levels?|tiers?|grades?)\b")
# Work that isn't the whole year's 2,080 hours
_COUNT = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2})"
_LESS = r"(?<![\d.:$])(?:[1-9]|[12]\d|3\d)(?:\.\d+)?"
_NOT_FULL_YEAR = re.compile(
    r"(?i)\bpart[\s-]*time\b|\bseasonal\b|\bper[\s-]diem\b|\btemporary\b|\btemps?\b(?=\s*(?:$|[-,/)]|to\b|position|job|"
    r"role|work|assignment))|\bprn\b|\bon[- ]call (?:position|job|role)\b|\bintern(?:ship)?\b|\breduced hours\b|"
    rf"\b{_COUNT}[\s-]+month\b|\b{_COUNT}[\s-]+months?\s+(?:(?:per|a|each|of the)\s+year|contract|assignment|position|"
    r"term|role|job)|\b(?:less|fewer) than 40\b|\b(?:under|up to) 40 hours\b|"
    rf"{_LESS}\+?(?:\s*(?:-|–|to)\s*\d+)?\+?[\s-]*(?:hours?|hrs?)\.?[\s-]*(?:(?:per|an?|each|/)\s*)?"
    r"(?:work[\s-]?)?(?:week|wk|weekly)\b|"
    rf"\b(?:hours|hrs)(?:\s+(?:per|a)\s+week|\s*/\s*w(?:ee)?k)?\s*:\s*{_LESS}\b(?![:.,]?\d|\s*(?:am|pm|a\.m|p\.m))")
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
# this is a year or more behind, each year adds _RISE, so a figure is asked sooner than put under the law's.
# From: Arizona 15.65, the Industrial Commission of Arizona's for 2027; Tucson 16.00, the city's own page; Flagstaff
# reported as 18.95 and as 19.00, the higher kept; Nevada 12.00, its Labor Commissioner's, June 2026
FLOOR = Floor(2027, {"AZ": 15.65, "NV": 12.00}, {"flagstaff": 19.00, "tucson": 16.00})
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
_COUNTRY = {"us", "usa", "united states", "united states of america"}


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


def about_pay(label: str) -> bool:
    """Is a question about pay at all: one whose answer on a card names its application (config.save_answer)."""
    return bool(re.search(r"(?i)\b(?:salary|pay|compensation|wages?|rate)\b", label))


def units(words: str) -> set[str]:
    return {name for name, said in (("hour", _HOURLY), ("year", _YEARLY)) if said.search(words)}


def plain_heading(heading: str, title: str) -> bool:
    """May the box stand under this heading (both normalised; `title`: the job's)?"""
    return not heading or bool(title) and heading in (title, f"apply for {title}", f"application for {title}") \
        or _PLAIN_HEADING.fullmatch(heading) is not None


def asked(label: str, beside: str = "", number: bool = False) -> str | None:
    """Does a box ask for the pay wanted, and in which unit: "hour", "year", "either" (it names both), "" (it names
    none); None for any other question. Both normalised (autofill.norm): `label` the whole question, `beside` what
    stands next to the box. `number`: a box for a number alone, whose own label must name the unit."""
    if not _ASKED.fullmatch(label) or not _BESIDE.fullmatch(beside) \
            or _THE_EMPLOYERS.match(label) and not re.search(r"\b(?:you|your)\b", label):
        return None
    own, near = units(label), units(beside)
    if _SALARY_OR_HOURLY.search(label):
        own.add("year")
    if own and near and own != near or number and not own:
        return None  # (the two don't agree on the unit)
    both = own or near
    return "either" if len(both) == 2 else next(iter(both), "")


def _place(location: Any) -> tuple[str, str] | None:
    """The one place a location names, whole: its town ("" for none) and its state's code. None where any part of it
    is anything else ("+1 other location", "Denver", "Hybrid"): another place, or none."""
    from . import places  # (places reads autofill, which reads this module)

    said = re.sub(r"(?i)^(us|usa)-([a-z]{2})-", r"\1, \2, ", str(location or "").strip())
    town, state = "", ""
    parts = [" ".join(p.split()) for p in said.split(",")]
    for i, part in enumerate(parts):
        zipped = re.fullmatch(r"(.*?)\s*\d{5}(?:-\d{4})?", part)
        name = zipped[1] if zipped and (state or i) else part
        if not name and zipped or name.lower().replace(".", "") in _COUNTRY:
            continue
        code = _STATES.get(name.lower(), name if name in _STATES.values() else "")
        if code and not state:
            state = code
        elif not town and name and not code:
            town = name
        else:
            return None
    if not state or town and (state, places._key(town)) not in places.national():
        return None
    return town, state


def lowest_wage(location: Any, today: date | None = None) -> float:
    """The hourly wage no figure may be under where the job is: the state's or its town's own, where the location reads
    as that one place and nothing more."""
    place = _place(location)
    if place is None or place[1] not in FLOOR.states:
        return ELSEWHERE
    town, state = place
    wages = [FLOOR.states[state]] + [w for t, w in FLOOR.towns.items() if t in town.lower()]
    return max(wages) * _RISE ** max(0, (today or date.today()).year - FLOOR.year)


# The whole of a label that says a figure is the job's wage, and the whole of what may follow the figure
_PLAIN_LABEL = (r"(?:(?:the|our|job) )?(?:{place} )?(?:(?:base|hourly|annual|annualized|yearly|starting|hiring) )*"
                r"(?:pay|salary|wages?|compensation|rate|base|range)(?: (?:range|rate|scale|band))*"
                r"(?: (?:hourly|annual|annually|per hour|per year))?(?: {place})?(?: usd)?")
_PLAIN_AFTER = re.compile(
    r"(?i)[\s,()*+/-]*(?:(?:usd|us dollars|dollars)\b[\s,()*/-]*)?(?:(?:p/|per|an?)?\s*(?:hour|hr|h|hourly|year|yr|"
    r"annum|annual|annually|yearly)\b[\s,()*+/-]*)?(?:(?:usd|doe|dependent (?:up)?on experience|"
    r"depending on (?:\w+ )?experience|"
    r"based on (?:\w+ )?(?:experience|skills|qualifications)(?: and (?:experience|skills|qualifications))?|"
    r"commensurate with experience|(?:plus|and|\+) (?:full )?benefits|(?:plus|\+) (?:an? )?(?:annual )?bonus|"
    r"full[- ]time|paid (?:bi-?)?weekly)\b[\s,()*+/-]*)*(?:$|[.;|]\s*(?:$|(?=\s|[A-Z])))")


def _is_this_jobs(found: pay.Pay, text: str, place: tuple[str, str] | None, own_field: bool = False) -> bool:
    """Is a figure the text states plainly this job's wage: under a plain pay label (`own_field`: or none), perhaps with
    the job's own state or town, with nothing after it that changes it, and not under another's heading?"""
    label = " ".join(re.sub(r"[^a-z0-9]+", " ", found.label.lower()).split())
    names = []
    if place is not None:
        states = [place[1].lower(), *[n for n, code in _STATES.items() if code == place[1]]]
        town = re.sub(r"[^a-z0-9]+", " ", place[0].lower()).strip()
        names = [*([f"{town} {s}" for s in states] + [town] if town else []), *states]
    where = rf"(?:{'|'.join(map(re.escape, names))})" if names else r"(?!)"
    if not (own_field and not label) and not re.fullmatch(_PLAIN_LABEL.replace("{place}", where), label):
        return False
    start, end = found.at
    if not _PLAIN_AFTER.match(text[end:].split("\n", 1)[0]):
        return False
    before = text[:start].split("\n")
    over = [line.strip() for line in before[:-1] if line.strip()]
    if not before[-1].strip(" \t$"):
        over = over[:-1]  # (its label is the line above)
    return not (over and len(over[-1]) <= 60 and not over[-1].endswith(".") and _ANOTHER.search(over[-1]))


def _agree(a: pay.Pay, b: pay.Pay) -> bool:
    """Do two pays give the same figures, one perhaps the other's by 2,080 hours?"""
    if a.period not in ("hour", "year") or b.period not in ("hour", "year"):
        return False
    return all((x is None) == (y is None) and (x is None or y is None or math.isclose(
        _in(x, a.period, b.period), y, rel_tol=0.001 if a.period == b.period else 0.01))
        for x, y in ((a.min, b.min), (a.max, b.max)))


def _stated_once(job: dict[str, Any], found: pay.Pay) -> bool:
    """Does the posting give this pay and no other, as this job's wage? One read from its words must be plainly said
    there (`_is_this_jobs`); one from its data mustn't be said to be another thing's."""
    from .postings import MAX_DESCRIPTION  # (postings reads config, which reads this module)

    description = str(job.get("description") or "")
    if len(description) >= MAX_DESCRIPTION:
        return False  # (cut: what the rest says isn't known)
    place, plain = _place(job.get("location")), False
    for text, own_field in ((str(job.get("salary") or ""), True), (description, False)):
        for each in pay.stated(text, whole=own_field):
            after = text[each.at[1]:].split("\n", 1)[0].split(". ", 1)[0]
            if not _agree(each, found) or _ANOTHER.search(each.label) or _ANOTHER.search(after):
                return False
            plain = plain or _is_this_jobs(each, text, place, own_field)
    return plain or found.source != "text"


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
           span: bool = False, number: bool = False, named: bool = False,
           room: int | None = None, today: date | None = None) -> tuple[str, str] | None:
    """What goes in the box, and the rule it came by (its `said` is for the person), or None.

    `job`: the tracker's row, its description with it (without one, what the posting says of tips isn't known).
    `unit`: asked's. `kept`: the person's kept choice. `hourly`, `yearly`: the lowest pay the profile says they'd take,
    read only where the choice names none. `span`: the box asks for a range. `number`: a box that takes a number alone.
    `named`: the box's own label names its unit. `room`: the most characters it takes."""
    found = pay.from_fields(job)
    if found is None or not found.sure or found.min is None or found.period not in ("hour", "year") \
            or "description" not in job:
        return None
    words = "\n".join(str(job.get(k) or "") for k in ("title", "salary", "description"))
    if _TIPPED_WORK.search(str(job.get("title") or "")) or _NOT_ALL_WAGE.search(words) or any(
            _PAY_SAID.search(m["before"]) or not _PERKS.search(m["before"]) for m in _COUNTS_MORE.finditer(words)) \
            or not _stated_once(job, found):
        return None
    part = _NOT_FULL_YEAR.search(f"{str(job.get('employment_type') or '').replace('_', ' ')}\n{words}") is not None
    low, high, period = found.min, found.max if found.max is not None else found.min, found.period
    if low > high:
        return None
    least = _least_said(kept)
    if least is None and (m := _CHOSEN.match(kept)) and m["rest"].strip(" .,"):
        return None  # (words after the choice that don't read: what they'd take isn't known)
    to = unit if unit in ("hour", "year") else period
    if part and (period == "year" or to != period):
        return None  # (not the year's 2,080 hours)
    floor = 0.0
    if least is not None and least.min is not None:
        if part and least.period != period:
            return None
        floor = _in(least.min, least.period, period)
    else:
        mine, other = (hourly, yearly) if period == "hour" else (yearly, hourly)
        if mine is not None:
            floor = mine
        elif other is not None:
            if part:
                return None
            floor = _in(other, "year" if period == "hour" else "hour", period)
    if floor > high:
        return None  # (it pays less than they'd take: theirs to say)
    law = _in(lowest_wage(job.get("location"), today), "hour", period)
    middle = (low + high) / 2
    value, bottom = max(middle, floor), max(low, floor)
    if value < law or span and bottom < law:
        return None
    if number and (span or not named or unit not in ("hour", "year")):
        return None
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
    if room is not None and len(said) > room and not span and named and unit in ("hour", "year"):
        said = _number(_in(value, period, to), to)  # (its label says the unit)
    if room is not None and len(said) > room:
        return None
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

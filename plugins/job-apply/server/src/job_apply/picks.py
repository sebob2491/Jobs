"""Which openings the desk would recommend, and which of those autopilot may take: rows in, rows out. Nothing here
reads a file or a browser; the caller reads what it needs (the rows and settings the desk's page gets, and Rules).

`hides` and `recommended` are a port of static/desk.html's `filtered` and `toRecommend`, so that what autopilot
takes is what the page would tick with "Select recommended" (tests/test_picks.py holds the two to each other in a
real page). Change the two together."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .ats import detect_ats
from .config import HUMAN_SUBMIT_ONLY
from .tracker import company_key

Row = Mapping[str, Any]

# (desk.html's DONE and UNDER_WAY)
_DONE = frozenset({"applied", "interviewing", "offer", "rejected", "withdrawn", "skipped"})
_UNDER_WAY = frozenset({"submitted", "running", "queued", "ready", "needs_you"})
_SENT = frozenset({"applied", "interviewing", "offer", "rejected", "withdrawn"})
_DEGREE_LEVEL = {"high_school": 1, "associate": 2, "bachelor": 3, "master": 4, "doctorate": 5}

WALLED_A_DAY = 3  # applications a day, at most, to employers whose sites mostly ask for a bot check

# why autopilot leaves a recommended opening out, in the words the page says
SKIP_WORDS = {
    "theirs_to_send": "This one is yours. You added it or have it already, or it is sent on LinkedIn or Indeed.",
    "maybe_same": "It may be the same job as one you have already. Look at it yourself.",
    "unread": "The desk couldn't read the posting, so it can't tell what it asks for.",
    "far_unknown": "The desk can't tell how far from home it is.",
    "pay": "Its pay is under the least you set.",
    "resting": "This employer's site turned the desk away, so it is left alone for a day.",
    "employer_week": "Enough applications have gone to this employer this week.",
    "server_limit": "This employer's server answered that it has had too many requests, so it is left alone for now.",
    "walled": "This employer's site often asks to check you're not a robot, so only a few go there a day.",
    "new_employer": "Only a list update added this employer. Autopilot waits until a new version of the plugin has it.",
}


# ------------------------------------------------------------- what the page hides
def _fit(row: Row) -> Mapping[str, Any]:
    return row.get("fit") or {}


def _theirs(row: Row) -> bool:
    """What the person has already had to do with, which no filter hides (not one only saved by the desk's Apply)."""
    return bool(row.get("added") or row.get("run") or (
        row.get("job_id") is not None and row.get("status") and row["status"] != "skipped"
        and not row.get("desk_saved")))


def _is_remote(row: Row) -> bool:
    return bool(row.get("workplace") and row["workplace"].get("value") == "remote")


def _within_miles(row: Row, most: float | None) -> bool:
    miles = row.get("miles")
    if not most or not miles or not miles.get("sure") or _is_remote(row):
        return True
    return (miles.get("miles") or 0) <= most


def _pays_enough(row: Row, floor: float | None) -> bool:
    pay = row.get("pay")
    return not floor or not pay or not pay.get("sure") or pay.get("top") is None or pay["top"] >= floor


def _posted_within(row: Row, days: int | None) -> bool:
    return not days or row.get("posted_days") is None or row["posted_days"] <= days


def _workplace_fits(row: Row, chosen: list[str]) -> bool:
    place = row.get("workplace")
    return not place or not place.get("sure") or place.get("value") in chosen


def _types_fit(row: Row, chosen: list[str]) -> bool:
    types = (row.get("job_types") or {}).get("types") or []
    for axis in (("full_time", "part_time"), ("contract", "temporary", "internship", "per_diem")):
        mine = [t for t in types if t in axis]
        asked = [t for t in chosen if t in axis]
        if mine and asked and not any(t in asked for t in mine):
            return False
    return True


def _system_fits(row: Row, chosen: list[str]) -> bool:
    system = row.get("system")
    return not system or system.get("key") in chosen


def _meets(facts: Mapping[str, Any], asked: str, degree: str | None) -> bool:
    """One pressed requirement chip against an opening's facts: only a sure reading ever hides."""
    if asked == "no_clearance":
        return not facts.get("clearance_sure") or (not facts.get("clearance") and not facts.get("clearance_later"))
    if asked == "degree":
        said = facts.get("degree")
        return (not facts.get("degree_sure") or not said or said == "high_school"
                or bool(facts.get("degree_or_equivalent"))
                or _DEGREE_LEVEL.get(said, 0) <= _DEGREE_LEVEL.get(degree or "", 1))
    if asked == "day_shift":
        return not (facts.get("shift_sure") and facts.get("shift") == "other")
    if asked == "travel_25":
        travel = facts.get("travel")
        return not (facts.get("travel_sure") and travel is not None and travel > 25)
    if asked == "entry_level":
        return facts.get("level") not in ("senior", "mid")
    if asked == "not_senior":
        return facts.get("level") != "senior"
    return True


def _words_of(name: Any) -> str:
    return " ".join(str(name or "").split()).lower()


def hides(row: Row, settings: Mapping[str, Any], degree: str | None) -> str:
    """The code of the filter that hides an opening on the desk's page, or "" (desk.html's `filtered`): "not_handled"
    or "handled" (Only where the desk goes all the way, and Troubleshooting), "min_pay", "posted_within",
    "within_miles", a chip's setting ("workplace", "job_types", "systems", "requirements") or "companies".
    `settings` are the ones the desk's state gives the page, `degree` the highest the profile says it has."""
    if settings.get("handled_only"):
        if not (row.get("handled") or _theirs(row)):
            return "not_handled"
    elif settings.get("troubleshoot") and row.get("handled") and not _theirs(row):
        return "handled"
    if _theirs(row):
        return ""
    if not _pays_enough(row, settings.get("min_pay")):
        return "min_pay"
    if not _posted_within(row, settings.get("posted_within")):
        return "posted_within"
    if not _within_miles(row, settings.get("within_miles")):
        return "within_miles"
    for name, fits in (("workplace", _workplace_fits), ("job_types", _types_fit), ("systems", _system_fits)):
        if settings.get(name) and not fits(row, settings[name]):
            return name
    facts = _fit(row).get("facts") or {}
    if not all(_meets(facts, asked, degree) for asked in settings.get("requirements") or []):
        return "requirements"
    chosen = settings.get("companies") or []
    if chosen and not any(_words_of(c) in _words_of(row.get("company")) for c in chosen):
        return "companies"
    return ""


def _rank(row: Row) -> float:
    fit = _fit(row)
    said = fit.get("rank")
    if said is None:
        said = fit.get("score")
    return said or 0


def recommended(rows: Sequence[Row], settings: Mapping[str, Any], degree: str | None) -> list[Row]:
    """What "Select recommended" would tick on the desk's page with nothing typed in its search box and nothing ticked,
    in its order (desk.html's `toRecommend`)."""
    troubleshoot, handled_only = settings.get("troubleshoot"), settings.get("handled_only")
    first_at: dict[Any, Row] = {}  # (the page looks a row up by its address: the first one there)
    for r in rows:
        first_at.setdefault(r.get("url"), r)

    def selectable(url: Any) -> bool:
        r = first_at[url]
        run = r.get("run")
        return (not r.get("indeed") and not hides(r, settings, degree) and r.get("status") not in _DONE
                and not (run and run.get("status") in _UNDER_WAY) and not r.get("not_interested"))

    def wanted(r: Row) -> bool:
        if r.get("indeed") or not (troubleshoot or _fit(r).get("recommended")):
            return False
        if r.get("status") in _DONE or r.get("run") or not selectable(r.get("url")):
            return False
        if handled_only:
            return bool(r.get("handled"))
        return not r.get("handled") if troubleshoot else True

    def employer(r: Row) -> str:
        return str(r.get("company") or "").strip().lower()

    picked = {employer(r) for r in rows if r.get("run")}
    # the same job at several places of one employer: the nearest that would be ticked, and none where one of them is
    # tried, under way or finished already
    stores: dict[str, list[Row]] = {}
    for r in rows:
        if r.get("same_job"):
            stores.setdefault(r["same_job"]["key"], []).append(r)
    store: set[Any] = set()
    for members in stores.values():
        def taken(r: Row) -> bool:
            job = r["same_job"]
            sent_earlier = job.get("sent", 0) > 0 and not job.get("sent_today") and r.get("status") in _SENT
            return bool(job.get("sent_today") or (r.get("run") and r["run"].get("status") != "submitted")
                        or (r.get("status") in _DONE and not sent_earlier))

        if any(taken(r) for r in members):
            continue
        first = next((r for r in sorted(members, key=lambda r: r["same_job"].get("place", 0)) if wanted(r)), None)
        if first is not None:
            store.add(first.get("url"))
    out: list[Row] = []
    for r in sorted(rows, key=lambda r: -_rank(r)):
        if not wanted(r) or (r.get("same_job") and r.get("url") not in store):
            continue
        who = employer(r)
        if troubleshoot and who and who in picked:
            continue
        picked.add(who)
        out.append(r)
    return out


# ------------------------------------------------------------- what autopilot takes
def likely_tier(company: Any, systems: Collection[str], handled: bool, usual: Collection[str],
                walled: Collection[str], checked_host: bool = False) -> float:
    """How likely an application is to go all the way, lowest first (desk.likely_order, for_autopilot): 0 where the
    live check went all the way, 1 on a job system it usually does (`usual`), 2 the rest, 2.5 an employer the desk has
    no history at on the host of one that met bot checks (`checked_host`: desk.on_checked_host), 3 the person's in any
    case (LinkedIn's and Indeed's, and employers in `walled`, lower-case names)."""
    if set(systems) & HUMAN_SUBMIT_ONLY or str(company or "").strip().casefold() in walled:
        return 3
    if checked_host:
        return 2.5
    if handled:
        return 0
    return 1 if set(systems) & set(usual) else 2


@dataclass(frozen=True)
class Rules:
    """What the caller read for one pick."""

    room: int = 10  # how many may still be taken today
    per_employer: int = 2  # applications to one employer in 7 days
    week: Mapping[str, int] = field(default_factory=dict)  # company_key: what counts against its week already
    resting: Collection[str] = ()  # company_keys whose site turned the desk away lately
    walled: Collection[str] = ()  # desk.bot_check_employers(): names in lower case
    walled_taken: int = 0  # how many of those were taken today already
    walled_most: int = WALLED_A_DAY  # and the most of them a day (the person's own batch has no limit of the day's)
    checked_hosts: Collection[str] = ()  # addresses of openings desk.on_checked_host says yes to
    usual: Collection[str] = ()  # desk.usual_systems()
    maybe_same: Collection[str] = ()  # addresses of openings that may be the same job as one the desk has
    had: Collection[int] = ()  # jobs the ledger holds: left out after the picking, so a chain opens no other store
    pack_added: Collection[str] = ()  # employers (as the rows name them) only a list update added
    key: Callable[[str], str] = company_key  # an employer as the week and the rest count it (tracker.week_key)


@dataclass(frozen=True)
class Skipped:
    """A recommended opening autopilot left out, and why (a key of SKIP_WORDS)."""

    url: str
    title: str
    company: str
    code: str

    @property
    def words(self) -> str:
        return SKIP_WORDS[self.code]


def _systems_of(row: Row) -> set[str]:
    return {str(row.get("ats") or ""), str((row.get("system") or {}).get("key") or ""),
            detect_ats(str(row.get("url") or ""))}


def _why_not(row: Row, settings: Mapping[str, Any], rules: Rules) -> str:
    """Why this opening is never autopilot's to take, whatever else is picked; "" when nothing says so."""
    if _theirs(row) or _systems_of(row) & HUMAN_SUBMIT_ONLY:
        return "theirs_to_send"
    if str(row.get("company") or "") in rules.pack_added:
        return "new_employer"
    if row.get("url") in rules.maybe_same:
        return "maybe_same"
    if not (_fit(row).get("facts") or {}).get("read"):
        return "unread"
    if settings.get("within_miles") and not (row.get("miles") or {}).get("sure") and not _is_remote(row):
        return "far_unknown"
    floor, pay = settings.get("min_pay"), row.get("pay")
    if floor and pay and pay.get("top") is not None and pay["top"] < floor:  # (read from the text too)
        return "pay"
    if rules.key(str(row.get("company") or "")) in rules.resting:
        return "resting"
    return ""


def for_autopilot(rows: Sequence[Row], settings: Mapping[str, Any], degree: str | None,
                  rules: Rules) -> tuple[list[Row], list[Skipped]]:
    """The recommended openings autopilot takes now, the likeliest first (then rank, nearest, newest), at most
    `rules.room`, and the ones it left out with why. An employer's week is counted as the picking goes on. One that
    only the day's room left behind is in neither list. Never what Troubleshooting would add to the recommended."""
    def order(r: Row) -> tuple[Any, ...]:
        miles = (r.get("miles") or {}).get("miles")
        days = r.get("posted_days")
        tier = likely_tier(r.get("company"), _systems_of(r), bool(r.get("handled")), rules.usual, rules.walled,
                           r.get("url") in rules.checked_hosts)
        return (tier, -_rank(r), miles is None, miles or 0, days is None, days or 0)

    taken: list[Row] = []
    skipped: list[Skipped] = []
    week = dict(rules.week)
    walled = rules.walled_taken
    for row in sorted(recommended(rows, {**settings, "troubleshoot": False}, degree), key=order):
        company = str(row.get("company") or "")
        if row.get("job_id") in rules.had:  # (autopilot had it: not taken again, nor said)
            continue
        key = rules.key(company)
        hard = company.strip().casefold() in rules.walled
        code = _why_not(row, settings, rules)
        if not code:
            if len(taken) >= rules.room:
                continue
            if week.get(key, 0) >= rules.per_employer:
                code = "employer_week"
            elif hard and walled >= rules.walled_most:
                code = "walled"
        if code:
            skipped.append(Skipped(str(row.get("url") or ""), str(row.get("title") or ""), company, code))
            continue
        week[key] = week.get(key, 0) + 1
        walled += hard
        taken.append(row)
    return taken, skipped

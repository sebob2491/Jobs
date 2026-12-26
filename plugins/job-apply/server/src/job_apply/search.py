"""Search a company's openings through its applicant tracking system's public JSON API.

Each company in data/companies.yaml may carry a `search` block naming one of:

    workday:         https://<tenant>.wd<N>.myworkdayjobs.com/<site>   (or a list of such sites)
    greenhouse:      <board token>
    lever:           <company slug>
    eightfold:       {host: careers.example.com, domain: example.com}
    smartrecruiters: <company identifier>
    oracle:          {host: xxxx.fa.us2.oraclecloud.com, site: CX_1001}
    applicantstack:  <board name>
    taleo:           {host: myhiring.kforce.com, section: ex, portal: 101430233}  (Taleo career sections)
    talemetry:       <job site address>     (Symplr Talemetry job sites: Valleywise Health)
    phoenixchildrens: <job site address>    (Phoenix Children's own job site)
    jibe:            <Jibe site host>       (iCIMS's Jibe job sites: jobs.sprouts.com)
    talentbrew:      {host: www.commonspirit.careers, org: 35300}  (Radancy TalentBrew career sites)
    careerpages:     {url: https://www.azstatejobs.gov, state: AZ}  (career-pages.com job sites)
    jobvite:         <company>              (jobs.jobvite.com/<company>)
    neogov:          <agency>               (NEOGOV's www.governmentjobs.com/careers/<agency>: public agencies;
                                            {agency: .., place: "Clark County, NV"} for a board naming no place)
    amazon:          {loc_query: "Phoenix, AZ, USA", latitude: .., longitude: .., radius: 50km}  (amazon.jobs)
    randstad:        https://www.randstadusa.com/jobs/internal  (Randstad's own jobs)
    mcloud:          {company: companies/<id>}  (a Google Cloud Talent search at jobsapi-google.m-cloud.io:
                                            Edward Jones)
    kpmg:            ["Phoenix, AZ", ...]  (KPMG's own job search: its place filter's values)
    avature:         {url: <search page>, state_field: 9336, states: {AZ: 690346}}
                                            (Avature career portals: Deloitte; its State filter's values)
    csod:            <career site address>  (Cornerstone OnDemand career sites:
                                            https://linde.csod.com/ux/ats/careersite/23/home?c=linde)
    phenom:          {host: careers.emdgroup.com, country: us, lang: en_us}
                                            (Phenom career sites' own search: EMD Electronics)
    paylocity:       https://recruiting.paylocity.com/recruiting/jobs/All/<id>/<name>
                                            (Paylocity job boards, one page: AGS)
    google_careers:  {location: "Henderson, NV, USA"}  (Google's own careers site: one place's first page only)
    icims:           <portal name>          (read in the browser)
    paycom:          <career portal key>    (read in the browser)
    ukg:             <job board address>    (UKG Pro / UltiPro; read in the browser)
    rmk:             {url: <search page>}   (SuccessFactors' newer job search; read in the browser)
    successfactors:  <career site address>  (SuccessFactors career sites' search pages)
    sfclassic:       {site: https://career8.successfactors.com, company: <id>}
                                            (SuccessFactors' older career sites; read in the browser)
    infor:           {url: <job board page>} (Infor CloudSuite HCM; read in the browser)
    sitecore:        {url: ..., api: ...}   (ASML; read in the browser)

Companies without one (SuccessFactors sites, custom pages) are searched in the
browser instead. These endpoints are what the careers pages themselves call;
requests are few and sequential per company.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
import copy
import email.utils
import functools
import html
import json
import math
import re
import time
import unicodedata
import weakref
from collections.abc import AsyncIterator, Collection, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit

import httpx
import yaml
from bs4 import BeautifulSoup

from . import config
from . import workplace as wplace
from .ats import ATS_NAMES, csod_parts, shared_system, workday_parts
from .autofill import US_STATES, norm, within_words
from .pay import fields as pay_fields
from .pay import parse_pay
from .postings import (USER_AGENT, csod_context, csod_place, html_to_text, icims_workplace, place_in_text, posted_date,
                       said_workplace, smartrecruiters_workplace, successfactors_place, successfactors_workplace)

if TYPE_CHECKING:
    from .places import Place

WORKDAY_PAGE = 20  # Workday rejects larger pages
MAX_ALTERNATIVES = 4
# Semiconductor equipment roles, used when the profile names no target titles.
DEFAULT_TITLES = ["field service", "customer service engineer", "customer engineer", "equipment technician"]
FETCH_WHEN_FILTERING = 60  # results to scan per search when filtering by location (or date) ourselves
EMPLOYERS_AT_ONCE = 24  # employers searched at the same time (each its own site, and each site asked at its own pace)
EMPLOYER_SECONDS = 120  # one employer's searches, all its wordings, at most (the slowest take ~30 s); then they stop
# An hourly employer (a chain with hundreds of openings under a dozen titles) is asked once, by place, with no title,
# and its openings are kept by all the person's titles here; its requests are paced, for a site answers a quick burst
# with a security check (a Workday site did, after about 15 requests).
HOURLY_LISTS = frozenset({"hourly-chains", "phoenix-hourly-local"})  # the lists of hourly employers (marked at load)
# a list name a person's file may still hold, and the lists it names now: the Phoenix hourly list was split so that Las
# Vegas has the chains too, and a person who had it keeps every employer they had
LIST_ALIASES = {"phoenix-hourly": ("hourly-chains", "phoenix-hourly-local")}
# the searches an hourly employer is asked once, by place (a NEOGOV board is the agency's own, read whole whatever the
# wording and kept by every title here: City of Scottsdale's, Dec 2026)
# NEOGOV's agencies share one host (www.governmentjobs.com), so once an hourly one has been searched, any NEOGOV
# employer's requests in this process keep the same pace for as long as a site's pace is kept (only slower, never other)
BY_PLACE = frozenset({"workday", "phenom", "oracle", "neogov"})
HOURLY_FETCH = 400  # openings asked for by place
HOURLY_KEEP = 40  # openings kept for an hourly employer (a chain's: Fry's has 41 of the starter titles near Phoenix)
# how many openings an hourly employer keeps where more than the limit asked for: 0 (as asked) except while the desk's
# Find jobs runs (hourly_kept), so the tool's own limit_per_company stays what it says
_HOURLY_LIMIT: contextvars.ContextVar[int] = contextvars.ContextVar("hourly_limit", default=0)
HOURLY_SECONDS = 180  # an hourly employer's searches, at most (its requests are paced)
SITE_PAUSE = 2.0  # seconds between the starts of an hourly employer's requests to one site
# Workday limits requests per caller per data centre, across employers (the live check of Dec 17: 759 of 1,280 requests
# answered 429, 592 on wd1 and 143 on wd5, none on wd108, wd12 or wd504). A data centre (wdN) is one site for the pace,
# for every employer on it, and one that answered 429 rests.
WORKDAY_PAUSE = 0.25  # seconds between the starts of two requests to a Workday data centre that has answered 429
# requests to one data centre in flight at once, at most: what a first 429 catches already sent is that many at most
WORKDAY_AT_ONCE = 4
WORKDAY_REST = 5.0  # seconds a data centre that answered 429 is left alone, where it names no Retry-After
WORKDAY_REST_MOST = 120.0  # the longest a data centre is left alone for (a longer Retry-After counts as this)
WORKDAY_WAIT_MOST = 45.0  # a rest with longer than this left isn't waited out: the request ends as refused, unsent
WORKDAY_AGAIN = 60.0  # a 429 this soon after a rest ended doubles the next rest (5, 10, 20... seconds)
CLIENT_SIDE = {"greenhouse", "lever", "applicantstack", "paycom", "ukg", "sfclassic", "infor", "phoenixchildrens",
               "jobvite", "randstad", "kpmg", "neogov", "paylocity",
               "google_careers"}  # whole board at once; titles filtered here
# Searches that take the whole query and pace its wordings themselves (the State of Arizona's
# site, whose bot check a quick run of requests sets off; Avature portals, which read an
# opening's places once however many wordings find it)
OWN_WORDINGS = {"careerpages", "avature"}


def _now() -> float:
    return time.monotonic()


def _today() -> float:
    """The wall clock, seconds (the keep's: it has to mean the same after a restart, which `_now` doesn't)."""
    return time.time()


def is_hourly(company: dict[str, Any]) -> bool:
    """An employer of a list of hourly work (HOURLY_LISTS), as marked when it was loaded."""
    return company.get("hourly") is True


def by_place(company: dict[str, Any], kind: str, terms: list[str], near: bool = False) -> bool:
    """Is this employer's site asked once, by place, with no title? Only an hourly one's is (its requests are also
    paced and its answer kept), on a site that does that: an Oracle site for one state or around the home town
    (`near`: the home town and a distance are known); a Phenom site takes one state ("Phoenix" alone would be 400
    openings from anywhere); a Workday site says in its first answer whether it has a filter for the place
    (NoPlaceFilter when it has none); a NEOGOV board is read whole in either case, its places left to the location
    filter. Any other employer's Workday site is read whole where it has few openings (_workday), and its Oracle site
    by place only after a title finds more than one answer holds (_oracle)."""
    if not terms or kind not in BY_PLACE or not is_hourly(company):
        return False
    if kind == "oracle":
        return near or len(_area_states(terms)) == 1
    return kind != "phenom" or bool(_sf_state(terms))


# seconds an hourly employer's answer by place is kept: Find jobs pressed again (other titles) asks its site nothing,
# and the desk's own search every 12 hours (desk.html's STALE_SEARCH) always asks afresh
BY_PLACE_KEPT = 6 * 3600
KEEP_FORM = 1  # raised when a site's answer is read another way: what an older version kept is then not served


def _copy(listings: list[Listing]) -> list[Listing]:
    return [Listing(**{**asdict(item), "notes": list(item.notes)}) for item in listings]


class _Keep:
    """A few hours' keep (BY_PLACE_KEPT) of what an hourly employer's site answered by place (the list of openings,
    before the person's titles are applied), in one file of the desk's folder. Read once, when first asked for; an
    unreadable file, one of another shape or an entry that is no longer a Listing is empty (the site is then asked,
    as without a keep); a failure to write is passed over. Never used with `off` (JOB_APPLY_NEVER_SUBMIT=1: the live
    check always asks the sites; `fresh`)."""

    def __init__(self, off: bool) -> None:
        self.off = off
        self._entries: dict[str, tuple[float, list[Listing]]] | None = None

    @staticmethod
    def key(kind: str, config_: Any, terms: list[str]) -> str:
        return json.dumps([KEEP_FORM, kind, json.dumps(config_, sort_keys=True, default=str), sorted(terms)])

    @staticmethod
    def _fresh(at: Any) -> bool:
        return isinstance(at, (int, float)) and not isinstance(at, bool) and 0 <= _today() - at <= BY_PLACE_KEPT

    def _load(self) -> dict[str, tuple[float, list[Listing]]]:
        if self._entries is not None:
            return self._entries
        self._entries = {}
        try:
            raw = json.loads(config.by_place_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._entries
        if not isinstance(raw, dict):
            return self._entries
        for key, entry in raw.items():
            try:
                if self._fresh(entry["at"]):
                    # (copied here, so one that can't be copied, its notes no list, is passed over too)
                    self._entries[key] = (float(entry["at"]), _copy([Listing(**d) for d in entry["listings"]]))
            except (TypeError, KeyError, ValueError, AttributeError):
                continue
        return self._entries

    def get(self, key: str) -> list[Listing] | None:
        """A copy of the openings kept for this site and place, or None."""
        if self.off:
            return None
        got = self._load().get(key)
        return _copy(got[1]) if got is not None and self._fresh(got[0]) else None

    def put(self, key: str, found: list[Listing]) -> None:
        if self.off:
            return
        entries = self._load()
        entries[key] = (_today(), _copy(found))
        for old in [k for k, (at, _) in entries.items() if not self._fresh(at)]:
            del entries[old]
        with contextlib.suppress(OSError, TypeError, ValueError):  # (all or nothing, each writer's own temp file)
            config.write_text_atomic(config.by_place_path(), json.dumps(
                {k: {"at": at, "listings": [asdict(i) for i in items]} for k, (at, items) in entries.items()}))


# seconds the desk trusts what a site said about its own place filters (a Workday filter's ids, an Eightfold or an
# Oracle site that ignores the place asked): a week, and asked again at once when the kept answer stops working
FACTS_KEPT = 7 * 86400


class _Facts:
    """What sites have said about asking them by place, kept a week in one file of the desk's folder. Read once, when
    first asked for; an unreadable file or entry is none (the site is then asked, as without it); a failure to write
    is passed over."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, Any]] | None = None

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._entries is None:
            self._entries = {}
            try:
                raw = json.loads(config.site_facts_path().read_text(encoding="utf-8"))
                for key, entry in raw.items():
                    at = entry["at"] if isinstance(entry, dict) else None
                    if isinstance(at, (int, float)) and 0 <= _today() - at <= FACTS_KEPT:
                        self._entries[key] = entry
            except (OSError, ValueError, AttributeError, KeyError, TypeError):
                pass
        return self._entries

    def get(self, key: str) -> Any:
        entry = self._load().get(key)
        return entry.get("value") if entry else None

    def put(self, key: str, value: Any) -> None:
        self._load()[key] = {"at": _today(), "value": value}
        self._write()

    def forget(self, key: str) -> None:
        if self._load().pop(key, None) is not None:
            self._write()

    def _write(self) -> None:
        with contextlib.suppress(OSError, TypeError, ValueError):
            config.write_text_atomic(config.site_facts_path(), json.dumps(self._entries))


# the facts of the search running (None: nothing kept is read or written, as in the live check)
_FACTS: contextvars.ContextVar[_Facts | None] = contextvars.ContextVar("facts", default=None)
# what one employer's search has already found of its site, for its next wordings (its own task's)
_NOTES: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("notes", default=None)
# what an employer's own site said it has in the area (each place-filtered answer's total), for search_companies to say
# where it kept none of them
_COUNTED: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar("counted", default=None)


def _turned_away(why: Exception) -> None:
    """The site refused, or asked for a bot check (`why`), though what it gave before is returned without an error: its
    employer's search ends there, that is said for the employer whether or not a title is left to ask, and none of its
    postings are read (search_companies' `on_refused`)."""
    if (notes := _NOTES.get()) is not None:
        notes["refused"] = f"{type(why).__name__}: {str(why)[:200]}"


def _counted(total: int | None) -> None:
    said = _COUNTED.get()
    if said is not None and total:
        said.append(total)
# which rows of a search will be kept: (how many, how each ranks, lower first, None for one that won't be kept)
_WANTED: contextvars.ContextVar[tuple[int | None, Callable[[Listing], int | None]] | None] = \
    contextvars.ContextVar("wanted", default=None)
# set for an employer that isn't hourly: its Oracle or Eightfold site is asked for each title without the place first,
# which also gives what a read by place can't hold (a "Remote, United States" opening, one that names only the country)
_TITLE_FIRST: contextvars.ContextVar[bool] = contextvars.ContextVar("title_first", default=False)
# the person's home town and the miles they will go, where the search is around it (an Oracle site is asked so)
_NEAR: contextvars.ContextVar[tuple[Place, float] | None] = contextvars.ContextVar("near", default=None)
# ... and that town where they set no distance: an hourly employer's Oracle site that can't be read for the state is
# then asked for what is within HOME_AREA of it (Dollar General's, live Dec 26: a title finds 27,000 openings, none of
# the first 200 in Arizona), and by its titles too where that gives fewer of them than are kept
_HOME: contextvars.ContextVar[Place | None] = contextvars.ContextVar("home", default=None)
HOME_AREA = 100.0  # miles
_WITHIN: contextvars.ContextVar[float | None] = contextvars.ContextVar("within", default=None)


@contextlib.contextmanager
def within_distance(miles: float | None) -> Iterator[None]:
    """Searches within it ask a site that can be asked by distance for `miles` around the person's home town."""
    token = _WITHIN.set(miles)
    try:
        yield
    finally:
        _WITHIN.reset(token)


def wordings_for(kind: str, query: str) -> list[str]:
    """The searches a query makes on a site: one for a whole board read at once (titles are
    matched here) or a search that paces its own wordings, else one per wording."""
    return [query] if kind in CLIENT_SIDE or kind in OWN_WORDINGS else alternatives(query)
# Searches whose data only comes through the site's own page in the browser (ASML's
# Sitecore Discover widget; iCIMS portals, which turn away plain requests; Paycom, UKG
# Pro and SuccessFactors' newer search, whose APIs want the session their page sets up;
# SuccessFactors' older career sites, whose list the page's script draws; Infor CloudSuite
# boards, whose list call doesn't reliably answer plain requests).
# search_companies lists them under needs_browser and the search_company_jobs tool runs them.
BROWSER_SEARCHES = {"sitecore", "icims", "paycom", "ukg", "rmk", "sfclassic", "infor"}
RETRY_STATUS = {429, 500, 502, 503, 504}  # a passing problem on the site's side
RETRY_DELAY = 1.0  # seconds, doubled on the second retry
# A site that doesn't take a connection (down, a dead name) is tried twice, not three times, and each try waits
# CONNECT_WAIT seconds for it: it holds one of the search's places meanwhile (the live check: 126 s a dead site)
CONNECT_TRIES = 2
CONNECT_WAIT = 5.0
REQUEST_WAIT = 20.0  # seconds a request waits for its answer
RETRY_AFTER_MOST = 10.0  # seconds a site may ask to be left before the next try (Retry-After); longer is its answer


@dataclass
class Listing:
    company: str
    title: str
    url: str
    location: str = ""
    posted: str = ""
    external_id: str = ""
    ats: str = ""
    company_url: str = ""  # the employer's own page for the posting, when it differs from url
    notes: list[str] = field(default_factory=list)
    # the site's own location filter, applied with the area's state in its values, found it: its place is in the
    # area however the site names it ("Banner Heart Hosp (6750 E Baywood Ave)": the review of Oct 15), so
    # keep_listings keeps it and recommend() never holds it for that place
    in_area: bool = False
    # its pay, when the list gives it (pay.py: the figures, their period, where they came from); most lists don't, and
    # the posting read later says (recommend's take)
    pay_min: float | None = None
    pay_max: float | None = None
    pay_period: str = ""
    pay_source: str = ""
    pay_sure: bool = False
    # where it's done (workplace.py: remote, hybrid or onsite; "" unknown), and where that came from (structured: the
    # system's own field; location: its location's words); keep_listings reads the location for one the list didn't say
    workplace: str = ""
    workplace_source: str = ""
    # its employment type as the list words it ("Full Time", "Full-Time"; employment.types_of reads it), when it does
    employment_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        if not out["company_url"]:
            del out["company_url"]
        if not out["in_area"]:
            del out["in_area"]
        if not out["pay_period"]:  # (no pay given)
            for k in ("pay_min", "pay_max", "pay_period", "pay_source", "pay_sure"):
                del out[k]
        if not out["workplace"]:  # (not said)
            for k in wplace.FIELDS:
                del out[k]
        if not out["employment_type"]:
            del out["employment_type"]
        return out


class SearchError(Exception):
    def __init__(self, message: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # the site's HTTP answer, when it was one (a challenge page is said as a 403)


# The site never answered: no address for its name, no connection to it, or none in time (httpx's and the browser's
# words for it). Never a 4xx or 5xx, which is the site answering
_NO_ANSWER = re.compile(r"\bConnect(?:Error|Timeout)\b|net::ERR_(?:NAME_NOT_RESOLVED|NAME_RESOLUTION_FAILED|"
                        r"CONNECTION_(?:REFUSED|TIMED_OUT|RESET|CLOSED|FAILED)|ADDRESS_UNREACHABLE|TIMED_OUT|"
                        r"EMPTY_RESPONSE|INTERNET_DISCONNECTED|NETWORK_CHANGED)|goto: Timeout", re.I)
# a search's kind that is another's job system (ats.ATS_NAMES' keys)
_KIND_SYSTEM = {"oracle": "oracle_hcm", "rmk": "successfactors", "sfclassic": "successfactors"}


def no_answer(error: object) -> bool:
    """Is this error (or its words) a site that never answered?"""
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    return bool(_NO_ANSWER.search(str(error)))


def unreached_at(error: object) -> str:
    """The host a browser's error names ("net::ERR_NAME_NOT_RESOLVED at https://..."), or ""."""
    m = re.search(r"\bat (https?://\S+)", str(error))
    return (urlsplit(m.group(1)).hostname or "") if m else ""


def unanswered(host: str) -> str:
    """What's said of one employer's site that never answered its search."""
    return f"{host or 'The site'} didn't answer. The desk looks again at the next search."


def fails_with(host: str) -> str:
    """What stops answering together: every iCIMS portal (icims.com), a Workday data centre, or else the host alone."""
    if host == "icims.com" or host.endswith(".icims.com"):
        return "icims.com"
    return workday_centre(host) or host


# the host every employer of a kind is asked at, where the employers share one
_SHARED_HOSTS = {"icims": "icims.com", "greenhouse": "boards-api.greenhouse.io", "lever": "api.lever.co",
                 "smartrecruiters": "api.smartrecruiters.com"}

# called, for one employer's search, at each response that really came back from a site (_send)
_HEARD: contextvars.ContextVar[Callable[[], None] | None] = contextvars.ContextVar("heard", default=None)


def _heard() -> None:
    if (heard := _HEARD.get()) is not None:
        heard()


class Reach:
    """Which employers' sites answered one search, so that a job system that isn't answering is said once, not for each
    of its employers, the rest of those on the same server aren't asked in that search, and no site at all answering is
    said as the person's own connection. Only a site really asked over the network counts, for or against. No date and
    no cause: neither is known."""

    def __init__(self) -> None:
        self.systems: dict[str, str] = {}  # each employer to ask: its job system ("" for none)
        self.servers: dict[str, str] = {}  # ... and what it fails with, where that's known before it's asked
        self.failed: dict[str, str] = {}  # each that never answered: the host asked
        self.answered: set[str] = set()  # the job systems (or "") that answered
        self.heard: set[str] = set()  # ... and the servers
        self.skipped: set[str] = set()  # each not asked, as its server wasn't answering
        # each server's employers being asked now, of whom it isn't known yet whether they're silent
        self.asking: dict[str, set[str]] = collections.defaultdict(set)
        self._moved = asyncio.Event()  # (set, and a new one put in its place, as any of these changes)

    def add(self, name: str, kind: str, cfg: Any = None) -> None:
        system = _KIND_SYSTEM.get(kind, kind)
        self.systems[name] = system if system in ATS_NAMES and system != "company_site" else ""
        host = _SHARED_HOSTS.get(kind, "")
        if kind == "workday" and isinstance(cfg, str):
            host = urlsplit(cfg).hostname or ""
        self.servers[name] = fails_with(host) if host else ""

    def _silent(self, server: str) -> int:
        """How many of a server's employers were asked and never answered."""
        return sum(fails_with(h) == server for h in self.failed.values())

    def _move(self) -> None:
        moved, self._moved = self._moved, asyncio.Event()
        moved.set()

    @contextlib.asynccontextmanager
    async def turn(self, name: str, most: int) -> AsyncIterator[None]:
        """An employer's turn at the server it shares with others: until it has answered one, only `most` are asked, so
        one that isn't answering is found out by a few, however many are searched at once. The rest then come in too,
        to be given up on (given_up, looked at within it): once anything else has answered, or nothing else is left
        that may."""
        server = self.servers.get(name, "")
        while server and server not in self.heard:
            if (silent := self._silent(server)) < 2:
                wait = bool(self.asking[server]) and silent + len(self.asking[server]) >= most
            else:
                wait = not self.answered and any(self.asking.values())
            if not wait:
                break
            await self._moved.wait()
        self.asking[server].add(name)
        try:
            yield
        finally:
            self.not_silent(name)

    def not_silent(self, name: str) -> None:
        """This employer won't be one that never answered (or its turn is over): the next needn't wait to know."""
        self.asking[self.servers.get(name, "")].discard(name)
        self._move()

    def came_back(self, name: str) -> None:
        """A response came back from this employer's site, whatever it said."""
        if (server := self.servers.get(name, "")) not in self.heard or not self.answered:
            self.answered.add(self.systems.get(name, ""))
            self.heard.add(server)
            self._move()

    def note(self, name: str, host: str | None) -> None:
        """One employer's search as it ended: `host`, where it never answered; else None, for a site that did."""
        if host is None:
            self.answered.add(self.systems.get(name, ""))
            self.heard.add(self.servers.get(name, ""))
        else:
            self.failed[name] = host
        self._move()

    def given_up(self, name: str) -> bool:
        """Is this employer on a server that isn't answering (two of its employers so far, none of them answered, while
        something else did)? It isn't asked then."""
        server = self.servers.get(name, "")
        if (not server or server in self.heard or not self.answered
                or self._silent(server) < 2):
            return False
        self.skipped.add(name)
        return True

    def ask_after_all(self, name: str) -> bool:
        """Was this employer given up on, and has its server answered since (another of its employers, asked at the
        same time)? It's asked then."""
        if name not in self.skipped or self.servers[name] not in self.heard:
            return False
        self.skipped.discard(name)
        return True

    def say(self, errors: dict[str, str]) -> None:
        """Put what the search learned into its errors, in the person's words."""
        if not self.answered and len({fails_with(h) for h in self.failed.values()}) >= 2:
            for name in self.failed:
                errors.pop(name, None)
            errors["Your connection"] = ("Your computer couldn't reach any employer's site. Check your internet "
                                         "connection, then press Find jobs again.")
            return
        said: set[str] = set()
        for system in sorted({s for s in self.systems.values() if s}):
            names = [n for n, s in self.systems.items() if s == system]
            failed = [n for n in names if n in self.failed]
            skipped = [n for n in names if n in self.skipped]
            servers = {fails_with(self.failed[n]) for n in failed} | {self.servers[n] for n in skipped}
            if (not self.answered or system in self.answered or len(failed) < 2
                    or len(failed) + len(skipped) != len(names) or skipped and len(servers) > 1):
                continue
            for n in names:  # (those never asked too, where a caller has put what's said of them there: not_asked)
                errors.pop(n, None)
            said.update(names)
            errors[ATS_NAMES[system]] = (f"{ATS_NAMES[system]}, the job system {len(names)} of the employers in this "
                                         "search use, isn't answering. Nothing to do: the desk looks again at each "
                                         "search.")
        for name, host in self.failed.items():
            if name not in said:
                errors[name] = unanswered(host)
        for name in self.skipped - said:
            errors[name] = self.not_asked(name)

    def not_asked(self, name: str) -> str:
        """What's said of an employer given up on."""
        return (f"The desk didn't ask this site, as others on {self.servers[name]} didn't answer. The desk looks again "
                "at the next search.")


# a site's answers that end its employer's search (a bot check's SearchError says 403): it isn't asked again
REFUSED = (401, 403, 429)


class NoPlaceFilter(SearchError):
    """A site asked by place, with no title, has no filter of its own for the place: it is asked by title instead."""


# One try of each request, never waited on (the Job Desk's "Add an employer" test search: employers.py). A 429 or 5xx
# answer comes back at once and a transport error is raised at once; Find jobs leaves it False.
ONE_TRY: contextvars.ContextVar[bool] = contextvars.ContextVar("one_try", default=False)


BUILTIN_COMPANIES = "companies.yaml"  # in the plugin's data folder: semiconductor employers in Arizona
BUILTIN_LIST = "semiconductor-az"  # that list's name, for a person's own file to name it
# Other employer lists the plugin carries, by name: data/lists/<name>.yaml (phoenix-metro: large
# Phoenix-area employers in health care, education, finance, utilities and more)
LISTS_DIR = "lists"


def own_companies_path() -> Path:
    """A person's own employer list, in their own folder (~/.job-apply/companies.yaml)."""
    return config.home() / "companies.yaml"


def companies_path() -> Path:
    """The employer list Find jobs searches: the person's own when they have one."""
    own = own_companies_path()
    return own if own.exists() else employer_lists()[BUILTIN_LIST]


def employer_lists(shipped: bool = False) -> dict[str, Path]:
    """The employer lists, by name: the plugin's own (each read from the list-updates pack where it holds a newer one:
    config.data_file), then the lists only the pack has. The plugin's lists are never taken away by a pack. `shipped`:
    the plugin's own files alone, whatever pack is in use (what an employer's mail senders are read from)."""
    data = config.PLUGIN_ROOT / "data"
    lists = {BUILTIN_LIST: data / BUILTIN_COMPANIES if shipped else config.data_file(BUILTIN_COMPANIES)}
    folder = data / LISTS_DIR
    if folder.is_dir():
        lists.update({p.stem: p if shipped else config.data_file(f"{LISTS_DIR}/{p.stem}.yaml")
                      for p in sorted(folder.glob("*.yaml"))})
    if not shipped:
        for name, path in config.pack_lists().items():
            lists.setdefault(name, path)
    return lists


def _companies_in(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A list file's employers (those with a name) and the whole file, read once until it changes; the caller's own,
    to change as it likes."""
    mine = path == own_companies_path()  # (the person edits theirs by hand: looked at by its bytes)
    return copy.deepcopy(config._read_once("companies", path, lambda: _parse_companies(path, mine), by_bytes=mine))


def _parse_companies(path: Path, mine: bool) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    read = yaml.safe_load if mine else config.read_yaml  # (config.read_yaml: not for the person's own)
    try:
        data = read(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise ValueError(f"{path} can't be read: {str(e).splitlines()[0] if str(e) else type(e).__name__}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} should be written as `lists:` (the plugin's lists to search) and/or `companies:` "
                         "(employers of your own); see the plugin's templates/companies.example.yaml")
    # (`hourly` is made when a list is loaded, never read from a file)
    return [{k: v for k, v in c.items() if k != "hourly"} for c in data.get("companies") or []
            if isinstance(c, dict) and c.get("name")], data


def _list_names(data: dict[str, Any], path: Path) -> list[str]:
    """The plugin lists a person's file names: one name, or a list of them; an old name as the lists it names now."""
    names = data.get("lists")
    if names is None:
        names = []
    elif isinstance(names, str):
        names = [names]
    elif not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ValueError(f"{path}: `lists:` should be a list of the plugin's list names, such as "
                         "[phoenix-metro, semiconductor-az]")
    names = _current_lists(names)
    if data.get("include_builtin") is True and BUILTIN_LIST not in names:
        names = [*names, BUILTIN_LIST]
    return names


def _current_lists(names: list[str]) -> list[str]:
    """These list names, each old one (LIST_ALIASES) as the lists it names now, each once."""
    return list(dict.fromkeys(n for name in names for n in LIST_ALIASES.get(name, (name,))))


def _search_key(company: dict[str, Any]) -> str:
    """What an entry searches: two entries searching the same site are one employer, whatever
    each calls it ("Mayo Clinic", "Mayo Clinic (Arizona)")."""
    return json.dumps(company["search"], sort_keys=True, default=str) if company.get("search") else ""


def load_companies(shipped: bool = False) -> list[dict[str, Any]]:
    """The employers to search: the plugin's semiconductor list, or a person's own file
    (~/.job-apply/companies.yaml) in its place. Their file names the plugin's lists it wants
    (`lists: [phoenix-metro, semiconductor-az]`) and adds employers of its own (`companies:`,
    the same shape, kept as written); `include_builtin: true` is the semiconductor list too.
    A list's employer that one of theirs already covers (the same name, or the same site
    searched) is left out, as is one an earlier list has. Someone looking for HR work in
    Phoenix keeps their own file; nothing of theirs goes into the plugin. `shipped`: the plugin's own lists alone
    (employer_lists), a list only a list-updates pack has left out."""
    lists = employer_lists(shipped)
    own_path = own_companies_path()
    if not own_path.exists():
        return _companies_in(lists[BUILTIN_LIST])[0]
    own, data = _companies_in(own_path)
    names = _list_names(data, own_path)
    for name in names:
        if name not in lists and not shipped:
            raise ValueError(f"{own_path}: the plugin has no employer list named {name!r}; "
                             f"its lists are {', '.join(lists)}")
    return _with_lists(own, [lists[name] for name in names if name in lists])


def _with_lists(own: list[dict[str, Any]], paths: list[Path]) -> list[dict[str, Any]]:
    """These employers, then each list's that none before it has (the same name, or the same site searched). The
    person's own come first and win: a list's employer that is one of theirs by the desk's own test of a name
    (autofill._employer_key: "Example Fab, Inc." is their "Example Fab") is left out, a list-updates pack's new ones
    too."""
    from .autofill import _employer_key

    out = list(own)
    seen_names = {norm(c["name"]) for c in own}
    theirs = {_employer_key(c["name"]) for c in own} - {""}
    seen_sites = {_search_key(c) for c in own} - {""}
    listed: dict[str, dict[str, Any]] = {}  # (the lists' own employers kept, by name: never the person's)
    for path in paths:
        for company in _companies_in(path)[0]:
            if path.stem in HOURLY_LISTS:
                company["hourly"] = True
            key = _search_key(company)
            if norm(company["name"]) in seen_names or _employer_key(company["name"]) in theirs \
                    or key and key in seen_sites:
                # an employer on an hourly list and on another (Circle K: its head office, and its stores) is hourly
                # whichever list was read first; the entry kept is the first's
                if company.get("hourly") and norm(company["name"]) in listed:
                    listed[norm(company["name"])]["hourly"] = True
                continue
            seen_names.add(norm(company["name"]))
            seen_sites.add(key)
            listed[norm(company["name"])] = company
            out.append(company)
    return out


# The plugin's lists by what they cover, for the Job Desk's "What and where" (a list without one shows its name)
LIST_LABELS = {"semiconductor-az": "Arizona chip makers and their suppliers",
               "phoenix-metro": "Large Phoenix-area employers (health care, finance, government, staffing...)",
               "las-vegas": "Las Vegas-area employers that hire IT people (casinos, gaming tech, data centers...)",
               "hourly-chains": "Store, restaurant and warehouse chains that hire by the hour (Phoenix and Las Vegas)",
               "phoenix-hourly-local": "Phoenix-area grocers, Goodwill and Scottsdale that hire for hourly work"}
# What the desk's What and where to search window offers with one click (anything else is typed): the places the
# plugin's lists cover, and job titles by the kind of work they're for
PLACE_IDEAS = ["Phoenix, AZ", "Las Vegas, NV", "Remote"]
_TITLE_IDEAS = {
    "IT": ["Help Desk Technician", "IT Support Specialist", "Desktop Support Technician", "Systems Administrator",
           "Network Technician"],
    "Equipment": ["Field Service Engineer", "Equipment Technician", "Customer Engineer", "Maintenance Technician"],
    "HR": ["HR Generalist", "HR Coordinator", "Recruiter", "HR Assistant"],
}


def title_ideas(kinds: list[dict[str, Any]]) -> dict[str, list[str]]:
    """The window's groups of title ideas: the three it had, then one per kind of hourly work (data/job_kinds.yaml)
    under the kind's label; a kind labelled as a group already there adds none."""
    ideas = dict(_TITLE_IDEAS)
    for kind in kinds:
        ideas.setdefault(kind["label"], kind["titles"])
    return ideas


TITLE_IDEAS = title_ideas(config.job_kinds())
HOURLY_IDEAS = [label for label in TITLE_IDEAS if label not in _TITLE_IDEAS]  # (the groups of hourly work)
STARTER_TITLES = config.starter_titles()  # (the hourly titles that ask for little: the window's one button for them)
# The first-run setup's three kinds of work: the groups of title ideas each shows (hourly work shows the kinds from
# data/job_kinds.yaml instead) and the employer list each ticks by itself (the person can change the ticks)
PATH_GROUPS = {"office": ["IT", "HR"], "technician": ["Equipment"]}
# the areas each list is of (places.COVERED's names): the desk says a town is covered only where a ticked list is
LIST_AREAS = {"hourly-chains": ["Phoenix", "Las Vegas"], "phoenix-hourly-local": ["Phoenix"],
              "phoenix-metro": ["Phoenix"], BUILTIN_LIST: ["Phoenix"], "las-vegas": ["Las Vegas"]}
PATH_LISTS = {"hourly": ["hourly-chains", "phoenix-hourly-local"], "office": ["phoenix-metro"],
              "technician": [BUILTIN_LIST]}


def search_area() -> dict[str, Any]:
    """What and where Find jobs searches: the profile's job titles (preferences.titles; the first MAX_ALTERNATIVES
    are searched, and every one counts toward an opening's fit), the titles its kinds of hourly work add after them
    (preferences.job_kinds: `kind_titles`), the titles to leave out (preferences.avoid_titles:
    an opening whose title has one is never recommended) and places (preferences.locations), the plugin's lists the
    person's own companies.yaml names (the semiconductor list when they have none), each list's label and size, and
    how many employers of their own they added."""
    try:
        prof = config.Profile.load()
        places = [str(p) for p in config.listed(prof.get("preferences.locations")) if str(p).strip()]
        titles = [str(t).strip() for t in config.listed(prof.get("preferences.titles")) if str(t).strip()]
        avoid = prof.avoid_titles
        kinds = config.kind_titles(prof)
        chosen = config.chosen_kinds(prof)
    except ValueError:  # (a profile that doesn't read: said elsewhere)
        places, titles, avoid, kinds, chosen = [], [], [], [], []
    from . import employers  # (employers.py reads this module)

    own_path = own_companies_path()
    own: list[dict[str, Any]] = []
    names = [BUILTIN_LIST]
    if own_path.exists():
        try:
            own, data = _companies_in(own_path)
            names = _list_names(data, own_path)
        except ValueError:
            names = []
    lists = employer_lists()
    states = list(dict.fromkeys(s for p in places for s in _place_states(p)))
    return {"titles": titles, "kind_titles": kinds, "default_titles": DEFAULT_TITLES,
            "searched_titles": MAX_ALTERNATIVES,
            "avoid_titles": avoid, "places": places, "states": states, "lists": [n for n in names if n in lists],
            "own": len(own), "added": employers.added(own),
            "choices": [{"name": name, "label": LIST_LABELS.get(name, name), "count": _list_size(path)}
                                         for name, path in lists.items()],
            "place_ideas": PLACE_IDEAS, "title_ideas": TITLE_IDEAS, "hourly_ideas": HOURLY_IDEAS,
            "starter_titles": STARTER_TITLES, "kinds": chosen,
            "kind_choices": [{"id": k["id"], "label": k["label"], "titles": k["titles"]} for k in config.job_kinds()],
            "path_groups": PATH_GROUPS, "path_lists": PATH_LISTS, "list_areas": LIST_AREAS}


# (the desk asks every 1.5 s: each list read again only when it changes)
_LIST_SIZES: dict[Path, tuple[float, int]] = {}


def _list_size(path: Path) -> int:
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return 0
    if path not in _LIST_SIZES or _LIST_SIZES[path][0] != stamp:
        try:
            _LIST_SIZES[path] = (stamp, len(_companies_in(path)[0]))
        except ValueError:
            _LIST_SIZES[path] = (stamp, 0)
    return _LIST_SIZES[path][1]


_PLACE_STATE = re.compile(r",\s*([A-Za-z]{2})\b")


def _place_states(place: str) -> list[str]:
    """The US states a place names: "Phoenix, AZ" and "Phoenix, Arizona" one each, "Las Vegas" none."""
    states = [m.group(1).upper() for m in _PLACE_STATE.finditer(place) if m.group(1).upper() in US_STATES]
    padded = f" {norm(place)} "
    return states + [code for code, name in US_STATES.items() if f" {norm(name)} " in padded and code not in states]


# a title to leave out of one letter would leave out nearly everything; a level's ("Technician I", "V") is one
_LEVEL_LETTER = {"i", "v", "x"}


def _own_titles() -> list[str]:
    """The job titles the profile names (preferences.titles); none when it doesn't read."""
    try:
        return [t for t in (str(t).strip()
                            for t in config.listed(config.Profile.load().get("preferences.titles"))) if t]
    except ValueError:
        return []


# words a person might leave out, the first not in their job titles given as the example in a refusal
_AVOID_EXAMPLES = ("Senior", "Intern", "Call Center", "Night Shift", "Driver")


def _avoid_clash(avoid: list[str], titles: list[str]) -> None:
    """A ValueError, in plain words, when one of the titles to leave out is in a job title the person looks for
    (`titles`, theirs; the plugin's own when they have none): every one of those jobs would be left out."""
    targets = titles or DEFAULT_TITLES
    for word in avoid:
        if mine := next((t for t in targets if avoided_title(t, [word])), None):
            example = next((e for e in _AVOID_EXAMPLES
                            if not any(avoided_title(t, [e]) for t in targets) and e.casefold() != word.casefold()),
                           "another word")
            whose, them = ("a job title you look for", "your job titles") if titles else \
                ("one of the plugin's default job titles (you have none of your own)", "them")
            raise ValueError(f"“{word}” is in “{mine}”, {whose}: every one of those jobs would be left out. Leave out "
                             f"a word that isn't in {them}, such as {example}")


def _avoid_checked(avoid_titles: list[str], titles: list[str] | None) -> list[str]:
    """Titles to leave out as the person gave them (config.avoid_list: "Senior, Call Center" is two), refused in
    plain words when one would leave out what they look for (_avoid_clash: `titles`, or the profile's) or nearly
    everything (one letter), when one has no Latin letters to match, or when there are too many or one is too long."""
    avoid = config.avoid_list(avoid_titles)
    if len(avoid) > 20 or any(len(a) > 60 for a in avoid):
        raise ValueError("A few words or titles to leave out, each a few words such as Senior or Call Center")
    for word in avoid:
        words = _title_words(word)
        if not words and any(c.isalpha() for c in word):  # ("Менеджер": norm() keeps Latin letters only)
            raise ValueError(f"“{word}” has no Latin letters: titles to leave out are matched in Latin letters only "
                             "(A to Z, accents or not), such as Senior or Técnico")
        if not words:  # (only signs: no word a title could have)
            raise ValueError(f"“{word}” has no word to leave out: a word or a few, such as Senior or Call Center")
        if len(words) == 1 and not words.isdigit() and words not in _LEVEL_LETTER:
            raise ValueError(f"“{word}” is a single letter, in nearly every job title: leave out a word or a few, "
                             "such as Senior or Call Center")
    _avoid_clash(avoid, _own_titles() if titles is None else titles)
    return avoid


def set_search_area(places: list[str] | None = None, lists: list[str] | None = None,
                    titles: list[str] | None = None, avoid_titles: list[str] | None = None,
                    kinds: list[str] | None = None) -> dict[str, Any]:
    """_set_search_area, under profile.yaml's lock (config.PROFILE_LOCK): read, changed and written as one, so a
    Settings switch saved meanwhile is kept too."""
    with config.PROFILE_LOCK:
        return _set_search_area(places=places, lists=lists, titles=titles, avoid_titles=avoid_titles, kinds=kinds)


def _set_search_area(places: list[str] | None = None, lists: list[str] | None = None,
                     titles: list[str] | None = None, avoid_titles: list[str] | None = None,
                     kinds: list[str] | None = None) -> dict[str, Any]:
    """Change what and where Find jobs searches: the profile's job titles, the titles to leave out and places, and the
    plugin's lists in the person's own companies.yaml (made for them, with nothing else in it, when they have none),
    each changed in place. A place without its state, a title holding more than one, a list the plugin hasn't,
    nothing left to search, or a file this can't change is a ValueError, and then neither file is written."""
    writes: list[tuple[Path, str]] = []
    kept: list[str] | None = None
    named: list[str] | None = None
    avoid: list[str] | None = None
    if titles is not None:
        named = []
        for title in (" ".join(str(t).split()) for t in titles):
            if title and title.casefold() not in {t.casefold() for t in named}:
                named.append(title)
        # (a dozen of the person's own wording; the window's own ideas, the kinds of hourly work among them, as many
        # as they press: a person looking for any hourly work adds most of them)
        offered = {t.casefold() for ideas in TITLE_IDEAS.values() for t in ideas}
        if any(len(t) > 80 for t in named):
            raise ValueError("A few job titles, each a few words such as Help Desk Technician")
        if sum(t.casefold() not in offered for t in named) > 12:
            raise ValueError("At most 12 job titles of your own wording, besides the ones offered here: take a few out")
        if any(re.search(r"\||\sOR\s", t) for t in named):  # (the search reads either as two titles)
            raise ValueError("One job title each: add the others one at a time")
    if avoid_titles is not None:
        avoid = _avoid_checked(avoid_titles, named)
    elif named is not None:  # (new job titles, against the titles to leave out the profile has: one in them refused)
        try:
            kept_avoid = config.Profile.load().avoid_titles
        except ValueError:
            kept_avoid = []
        _avoid_clash(kept_avoid, named)
    if places is not None:
        kept = list(dict.fromkeys(" ".join(str(p).split()) for p in places if str(p).strip()))
        if len(kept) > 12 or any(len(p) > 80 for p in kept):
            raise ValueError("A few places, each a city and state such as Las Vegas, NV")
        for place in kept:
            states = _place_states(place)
            if norm(place) == "remote":
                continue
            if not states:
                raise ValueError(f"Add {place!r}'s state, such as Las Vegas, NV: Find jobs searches by state")
            if len(states) > 1:
                raise ValueError(f"{place!r} names {len(states)} states: one place each, separated with semicolons")
    if kept is not None or named is not None or avoid is not None or kinds is not None:
        writes.append(config.search_profile_text(places=kept, titles=named, avoid_titles=avoid, kinds=kinds))
    if lists is not None:
        known = employer_lists()
        names = _current_lists([str(n) for n in lists])
        unknown = [n for n in names if n not in known]
        if unknown:
            raise ValueError(f"No employer list named {', '.join(unknown)}; the lists are {', '.join(known)}")
        own_path = own_companies_path()
        own, data = _companies_in(own_path) if own_path.exists() else ([], {})
        if not names and not own:
            raise ValueError("Pick at least one employer list to search")
        if own_path.exists():
            text = config.set_yaml_value(own_path.read_text(encoding="utf-8"), ("lists",), names)
            if data.get("include_builtin") is True and BUILTIN_LIST not in names:
                text = config.set_yaml_value(text, ("include_builtin",), False)
        else:
            config.ensure_home()
            text = ("# Your own employer list for Find jobs and the Job Desk (its What and where window made it).\n"
                    "# lists: the plugin's employer lists to search. companies: employers of your own, in the shape\n"
                    "# of the plugin's templates/companies.example.yaml.\n"
                    f"lists: {json.dumps(names)}\ncompanies: []\n")
        writes.append((own_path, text))
    for path, text in writes:  # (both worked out first: neither is written unless both can be)
        config.write_text_atomic(path, text)
    return search_area()


def every_employer(shipped: bool = False) -> list[dict[str, Any]]:
    """The person's employers, then every plugin list's (the desk's troubleshooting searches them all). `shipped`: the
    lists that came with this version alone, never a list-updates pack's (employer_lists)."""
    return _with_lists(load_companies(shipped), list(employer_lists(shipped).values()))


@contextlib.contextmanager
def hourly_kept(limit: int = HOURLY_KEEP) -> Iterator[None]:
    """Within it, an hourly employer's searches keep up to `limit` openings (the others keep what is asked for): the
    desk's Find jobs, where a chain has dozens of openings of the one starter title (Fry's 41, near Phoenix)."""
    token = _HOURLY_LIMIT.set(limit)
    try:
        yield
    finally:
        _HOURLY_LIMIT.reset(token)


def kept_limit(company: dict[str, Any], limit: int) -> int:
    """How many openings one employer's search keeps: `limit`, or within hourly_kept() an hourly employer's forty."""
    return max(limit, _HOURLY_LIMIT.get()) if is_hourly(company) else limit


# A title a site's own jobs go by, asked there first where the person looks for it: a kind of work's first four titles
# say nothing of a coffee chain's one job ("Barista" is the food kind's eighth)
_SITE_TITLES = {"starbucks.eightfold.ai": ("barista",)}


def alternatives(query: str) -> list[str]:
    """'field service | equipment engineer' -> ['field service', 'equipment engineer']: the titles asked for of a site
    that must be asked by title, four at most. The query's own first four, unless they are all of one kind of hourly
    work and there are others (a long list written kind by kind): then the kinds are taken in turn (_spread)."""
    titles = all_alternatives(query)
    if len(titles) > MAX_ALTERNATIVES:
        titles = _spread(titles)
    return titles[:MAX_ALTERNATIVES] or [""]


def _spread(titles: list[str]) -> list[str]:
    """`titles` as they are, or, where the first MAX_ALTERNATIVES share a kind of work (data/job_kinds.yaml), in an
    order that takes the kinds in turn: each next one is the first left whose kinds have been taken from least. A
    title no kind names (the person's own wording) counts for none, so it keeps its place."""
    kinds: dict[str, set[str]] = {}
    for kind in config.job_kinds():
        for title in kind["titles"]:
            kinds.setdefault(title.casefold(), set()).add(kind["id"])
    if not set.intersection(*(kinds.get(t.casefold(), set()) for t in titles[:MAX_ALTERNATIVES])):
        return titles
    taken: collections.Counter[str] = collections.Counter()
    left, out = list(titles), []
    while left:
        title = min(left, key=lambda t: max((taken[k] for k in kinds.get(t.casefold(), ())), default=0))
        left.remove(title)
        out.append(title)
        taken.update(kinds.get(title.casefold(), ()))
    return out


def site_alternatives(block: Any, query: str) -> str:
    """`query` with a title the site's own jobs go by (_SITE_TITLES) put first, where the person looks for it."""
    words = _SITE_TITLES.get(str(block.get("host") if isinstance(block, dict) else ""), ())
    mine = [t for t in all_alternatives(query) if t.casefold() in words]
    return " | ".join([*mine, *[t for t in alternatives(query) if t not in mine]][:MAX_ALTERNATIVES]) if mine else query


def all_alternatives(query: str) -> list[str]:
    """Every title of a query, however many (alternatives keeps the first MAX_ALTERNATIVES)."""
    return [q.strip() for q in re.split(r"\s*\|\s*|\s+OR\s+", query or "") if q.strip()]


# A title's short ways of writing a word ("Equipment Tech II", "Field Service Engr", "Sr. Maint Tech"): a title's short
# word counts as the whole one, and a searched short word finds the whole one (the review of Oct 15: only a title word
# starting with the searched one counted). Only one way: a whole word never brings in its short one, so a target title
# never takes in every "Tech …" (the review of 0.3.189). ("Acct" isn't here: in a title it's an Account's, a sales job.)
_TITLE_SHORT = {"tech": ("technician",), "engr": ("engineer",), "mgr": ("manager",), "spec": ("specialist",),
                "rep": ("representative",), "admin": ("administrator",), "asst": ("assistant",),
                "coord": ("coordinator",), "assoc": ("associate",), "sr": ("senior",), "jr": ("junior",),
                "maint": ("maintenance",), "mfg": ("manufacturing",), "ops": ("operations",), "lab": ("laboratory",),
                "dept": ("department",), "med": ("medical",), "vet": ("veterinary",)}
# "Tech" is a technician's only right after the trade it's of, at the end of the title or before a level, a shift or a
# dash: "Equipment Tech II", "Sr. Maint Tech - Nights", "Pharmacy Tech"; never the technology trade's "Tech Lead",
# "Tech Sales", "Tech/Data Recruiter", "Recruiter - Tech" or "Ed Tech Coordinator" (the reviews of 0.3.189). ("Eng"
# isn't here either: a college's ENG course is English, and a search's "eng" finds "Engineer" as the word's start.)
_TECHNICIAN_TECH = re.compile(r"\b([a-z]+)\.?\s+tech\b\.?(?:\s+(?:i{1,3}|iv|v|[1-5]))?\s*(?:$|[-\u2013\u2014,(/|:]|"
                              r"\b(?:trainee|apprentice|1st|2nd|3rd|nights?|days?|swing|weekends?|shift)\b)", re.I)
# (the technology trade's words before it: "Hi Tech", "Ed Tech", "FinTech", "Ad Tech", "Bio Tech", "Health Tech")
_TECH_TRADE_BEFORE = {"hi", "high", "ed", "edu", "fin", "ad", "bio", "health", "clean", "info", "and", "or", "of",
                      "in", "for", "the", "a"}


def title_words(title: str) -> str:
    """A title's words as matched, each way of saying it among them: "HR Business Partner" is
    a human resources job, and "Human Resources Generalist" an HR generalist one; "Equipment Tech" a technician's."""
    return _words_of(str(title or ""))  # (a str, so it can be kept: a site's API may give anything)


@functools.lru_cache(maxsize=8192)
def _words_of(title: str) -> str:
    text = re.sub(r"\b(\d+)\s*hrs?\b", r"\1 hours", norm(title))  # a nurse's "12 Hr Nights" isn't HR
    if re.search(r"\bhuman resources?\b", text):
        text += " hr"
    if re.search(r"\bhr\b", text):
        text += " human resources"
    words = set(text.split())
    for short, fulls in _TITLE_SHORT.items():
        if short in words and (short != "tech" or any(m.group(1).lower() not in _TECH_TRADE_BEFORE
                                                       for m in _TECHNICIAN_TECH.finditer(title))):
            text += "".join(f" {full}" for full in fulls)
    return text


# a title's short ways of writing a word, the same word as the whole one, both ways ("Sr" for "Senior")
_SAME_WORD = {"sr": "senior", "jr": "junior", "mgr": "manager"}


def _title_words(text: str) -> str:
    """A title's words as avoided_title compares them: accents folded ("Técnico" is "Tecnico"), then norm()'s, each
    short way of writing a word as the word (_SAME_WORD). Only here: the answer rules keep norm() as it is."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", str(text or "")) if not unicodedata.combining(c))
    return " ".join(_SAME_WORD.get(w, w) for w in norm(folded).split())


def avoided_title(title: str, avoid: list[str]) -> str | None:
    """The first of `avoid` (preferences.avoid_titles, the person's words) that the title has as whole words, any
    case or accent: "Senior" in "Senior Technician" and "Sr. Technician", "call center" in "Call Center Agent"; never
    inside a word ("Senior" isn't in "Seniority Clerk")."""
    words = f" {_title_words(title)} "
    return next((a for a in avoid if _title_words(a) and f" {_title_words(a)} " in words), None)


def title_matches(title: str, query: str) -> bool:
    """Every word of at least one alternative appears in the title: as the start of a word
    ("engineer" ~ "engineering"), or the whole word for one of two letters ("HR" isn't "36 Hrs"). A short way of
    writing a word counts as the word, in the title (title_words) or the search ("engr" finds "Engineer")."""
    return _matches(str(title or ""), query)


@functools.lru_cache(maxsize=8192)
def _matches(title: str, query: str) -> bool:
    text = f" {title_words(title)} "

    def has(t: str) -> bool:
        return (f" {t} " if len(t) <= 2 else f" {t}") in text

    for alt in alternatives(query):
        if all(has(t) or any(has(full) for full in _TITLE_SHORT.get(t, ())) for t in norm(alt).split()):
            return True
    return False


# ---- a title of a kind of hourly work (data/job_kinds.yaml: "Server", "Host", "Security Officer", "Cashier")
# A title the desk adds for a kind the person chose (preferences.job_kinds) is the desk's word for the work, short
# and plain, not the person's: it counts for a posting only where the posting is that job, never as the start of
# another word or a word in another job's title ("Windows Server Administrator", "Server Technician", "Chief
# Information Security Officer", "Custodian of Records": the reviews of 0.4.41, where each was recommended to a person
# looking for restaurant, guard or cleaning work). A title in the person's own list is read as it always was.

# what parts a posting's title: a dash, a comma, brackets, a slash, "and". Each part is read by itself: the job, a
# second job ("Server/Bartender"), or where and when it is ("Security Officer - Data Center", "Cashier (Part Time)")
_TITLE_PARTS = re.compile(r"[\u2013\u2014|:,;()\[\]/&+@#]|\s-+\s*|-+\s|\b(?:and|or)\b", re.I)
# words that dress a job without changing it: hours, shifts, levels
_TITLE_DRESS = frozenset(
    "part time full pt ft seasonal temporary temp overnight night nights day days evening evenings weekend weekends "
    "shift shifts 1st 2nd 3rd first second third on call per diem hourly entry level i ii iii iv v am pm now hiring "
    "immediate urgent new senior sr junior jr lead head trainee bilingual".split())
# another job's own word: a part of the title with one is that job, whatever else it says
_OTHER_ROLE = frozenset(
    "engineer engineers developer programmer administrator architect scientist analyst director manager supervisor "
    "superintendent professor attorney counsel paralegal physician nurse therapist pharmacist consultant accountant "
    "auditor recruiter designer president executive chief principal vp".split())
# after the title's own last word, a word that makes the part another job ("Server Technician", "Security Officer
# Program Specialist", "Cherry Picker Operator", "Custodian of Records", "Assistant to the Director"). Anything else
# may follow: the kind of place, a town, the pay, "Needed"
_JOB_AFTER = _OTHER_ROLE | frozenset(
    "technician specialist operator representative coordinator instructor teacher trainer mechanic installer agent "
    "officer banker pilot provider editor writer buyer planner estimator inspector advisor adviser broker trader "
    "underwriter adjuster admin sales marketing software hardware systems of to".split())
# ... and "driver", which makes it a driver's job (a city's "Packer Truck Driver" drives a refuse truck, its "Loader
# Driver" a loader), but for what a warehouse's own people drive, and a licence the job asks for ("Caregiver with
# Driver's License")
_DRIVEN_AT_WORK = frozenset({"forklift", "lift", "jack"})
_A_LICENCE = frozenset({"s", "license", "licence", "licensed"})
# a word before the title's that makes it another field's ("Information Security Officer", "Podcast Host", "Records
# Custodian", "Real Estate Sales Associate", "Facility Security Officer"); "data" too, but for a data center's
_OTHER_FIELD = frozenset(
    "information cyber cybersecurity infosec network it cloud software application applications system systems web "
    "mail database records evidence fund podcast tv radio show talk estate insurance financial mortgage inside "
    "enterprise b2b facility compliance product brand".split())
_HOURLY_SHORT = {"rep": "representative", "reps": "representatives", "assoc": "associate", "asst": "assistant",
                 "mgr": "manager", "tech": "technician"}
# a way of writing a title that is too plain to be found among other words: it counts only where it is the whole of
# the title, or all of it before a dash ("Warehouse - Nights", never "Warehouse Clerk")
_WHOLE_ONLY = frozenset({"warehouse"})
_BEFORE_DASH = re.compile(r"[\u2013\u2014]|\s-+\s*|-+\s")
# words that put a job over the others: a lead's, a coach's, a supervisor's, a manager's or a management job. Looked
# for where a title says what the job is (before any dash or bracket, and after a comma), never in where it is
_OVER_OTHERS = frozenset(
    "lead leads leader coach supervisor supervisors supervisory supv manager managers management leadperson leadman "
    "teamlead foreman captain sergeant keyholder".split())
# after a comma, these say so only where nothing but rank words stand with them: "Risk Management" is a department,
# "Coach Outlet" a shop, "Captain D's" a restaurant and "Lead Hill" a town
_OVER_BESIDE_A_RANK = frozenset("lead leads leader coach captain management".split())
# a keyholder's job by the key's number ("3rd Key")
_KEY_NUMBERS = frozenset("2nd 3rd second third".split())
# the words a part after a dash or in brackets may hold and still be a rank and nothing else ("Shift Lead")
_RANK_WORDS = _OVER_OTHERS | _KEY_NUMBERS | frozenset("team shift crew key holder assistant".split())
# as the last word after a dash or in brackets, these make it that rank whatever stands before them ("Grocery Lead");
# never "coach" (a shop) nor "captain" (a restaurant), which only a rank's own words can tell from a job
_ENDS_OVER = frozenset("lead leads leader supervisor manager".split())
_BRACKETED = re.compile(r"\([^)]*\)?|\[[^\]]*\]?")
_DASH = re.compile(r"[\u2013\u2014]|\s-+|-+\s")


def _over_others(title: str, own: set[str]) -> bool:
    """A posting's title makes it a lead's, coach's, supervisor's, manager's or management job, and the kind's title
    (`own`, its words) doesn't say so itself. "Stocker - Lead Hill" is a stocker's: what follows a dash or stands in
    brackets is where the job is, unless it is a rank and nothing else ("Cashier - Team Lead") or ends as one
    ("Stocker - Grocery Lead"). "Head" says so before the job's own word ("Head Cashier")."""
    def words_of(part: str) -> list[str]:
        return [_HOURLY_SHORT.get(w, w) for w in norm(part).split()]

    over = _OVER_OTHERS - own

    def says(words: list[str]) -> bool:
        pairs = set(zip(words, words[1:]))
        return bool(set(words) & over) or ("key", "holder") in pairs or any((n, "key") in pairs for n in _KEY_NUMBERS)

    def only_a_rank(words: list[str]) -> bool:
        kept = [w for w in words if w in _RANK_WORDS or not (w in _TITLE_DRESS or w.isdigit())]
        return says(kept) and all(w in _RANK_WORDS for w in kept)

    bare = _BRACKETED.sub(" ", title)
    main, *after_commas = bare.split(",")
    job, *places = _DASH.split(main)
    words = words_of(job)
    if says(words) or any(a == "head" and b in own for a, b in zip(words, words[1:])):
        return True
    for part in after_commas:
        first, *more = _DASH.split(part)
        said = words_of(first)
        if set(said) & (over - _OVER_BESIDE_A_RANK) or only_a_rank(said):
            return True
        places += more
    places += [p for piece in _BRACKETED.findall(title) for p in _DASH.split(piece.strip("()[]"))]
    return any(only_a_rank(said) or bool(said) and said[-1] in _ENDS_OVER - own for said in map(words_of, places))


def hourly_titles() -> dict[str, list[str]]:
    """Each title the kinds of hourly work name, casefolded, with the ways a posting writes it: itself, then the
    file's `also` for it ("janitor": ["Janitor", "Janitorial"])."""
    out: dict[str, list[str]] = {}
    for kind in config.job_kinds():
        for title in kind["titles"]:
            ways = out.setdefault(title.casefold(), [title])
            ways.extend(w for w in kind["also"].get(title, []) if w not in ways)
    return out


def _is_the_job(words: list[str], target: list[str]) -> bool:
    """One part of a posting's title is the job a kind's title names: the title's words there in their order, each
    whole (or its plural), no word after the last that makes it another job (_JOB_AFTER), none before or between that
    makes it another field's, and no other job's own word anywhere in the part."""
    mine = set(target)
    words = [w for w in words if w in mine or not (w in _TITLE_DRESS or w.isdigit())]
    if any(w in _OTHER_ROLE and w not in mine for w in words):
        return False
    found: list[int] = []
    for t in target:
        forms = {t, f"{t}s", f"{t}es"} | ({t[:-1]} if t.endswith("s") and len(t) > 3 else set())
        at = next((i for i in range(found[-1] + 1 if found else 0, len(words)) if words[i] in forms), None)
        if at is None:
            return False
        found.append(at)
    after = words[found[-1] + 1:] if found else []
    if not found or any(w in _JOB_AFTER and w not in mine for w in after):
        return False
    if "driver" not in mine and any(
            w == "driver" and (after[i - 1] if i else "") not in _DRIVEN_AT_WORK
            and (after[i + 1] if i + 1 < len(after) else "") not in _A_LICENCE for i, w in enumerate(after)):
        return False
    for i in range(found[-1]):
        if i in found or words[i] in mine:
            continue
        if words[i] in _OTHER_FIELD or (words[i] == "data" and words[i + 1] not in ("center", "centre", "centers")):
            return False
    return True


def hourly_title_matches(title: str, ways: list[str]) -> bool:
    """A posting's title is the job one of these ways of writing a kind's title names (_is_the_job, in one of the
    title's parts), no part of it ends as another job ("Engineer - Server Team"), and it isn't the job of the one over
    them ("Lead Cashier", "Stocking Coach, Management": _over_others). A way written with a slash ("Produce/Clerk") is
    read as one part where the title writes it so; one in _WHOLE_ONLY only as the whole title."""
    title = str(title or "")
    for way in ways:
        if "/" in way:
            title = re.sub(r"\s*/\s*".join(map(re.escape, way.split("/"))), way.replace("/", " "), title, flags=re.I)
    parts = [[_HOURLY_SHORT.get(w, w) for w in norm(part).split()] for part in _TITLE_PARTS.split(title)]
    targets = [norm(way).split() for way in ways]
    own = {w for t in targets for w in t}
    if _over_others(str(title or ""), own):
        return False
    for part in parts:
        plain = [w for w in part if not (w in _TITLE_DRESS or w.isdigit())]
        if plain and plain[-1] in _OTHER_ROLE and plain[-1] not in own:
            return False
    first = [w for w in norm(_BEFORE_DASH.split(title)[0]).split() if not (w in _TITLE_DRESS or w.isdigit())]
    return any(t and (first == t if " ".join(t) in _WHOLE_ONLY else any(_is_the_job(part, t) for part in parts))
               for t in targets)


def target_hit(title: str, targets: list[str], strict: Collection[str] = ()) -> str | None:
    """The first of a person's target titles a posting's title matches. A title in `strict` (casefolded: the titles
    the desk added for the kinds of hourly work they chose, config.kind_titles) only as hourly_title_matches reads
    it, in any of the ways the kinds file writes it; every other as title_matches always has."""
    ways = hourly_titles() if strict else {}
    for target in targets:
        key = str(target).strip().casefold()
        if (hourly_title_matches(title, ways.get(key) or [target]) if key in strict
                else title_matches(title, target)):
            return target
    return None


def title_in_query(title: str, query: str, strict: Collection[str] = ()) -> bool:
    """A posting's title is one of the query's titles, ALL of them (not the first MAX_ALTERNATIVES), each read as
    scoring reads it (target_hit): one in `strict` (casefolded: the titles the desk added for the kinds of hourly
    work the person chose) only where the posting is that job, any other as title_matches."""
    return target_hit(title, all_alternatives(query), strict) is not None


def _miles_from(near: Place | None, terms: list[str]) -> Callable[[Listing], float | None] | None:
    """How far an opening is from `near` (the miles of the nearest town its place names, None where none is known),
    or None without a home town, or with one outside the place searched (`terms`: a search of Nevada from a home in
    Arizona isn't ordered by the miles to Arizona)."""
    if near is None or location_matches(near.label, terms) is not True:
        return None
    from . import places  # (places reads this module)

    def miles(listing: Listing) -> float | None:
        said = places.away(near, listing.location)
        return None if said is None else float(said["miles"])
    return miles


def _each_title_in_turn(found: list[Listing], query: str, strict: Collection[str],
                        miles: Callable[[Listing], float | None] | None = None) -> list[Listing]:
    """The openings that are one of the query's titles (title_in_query), one of each title in turn, each title's in
    the site's order: the few an employer keeps (keep_listings' limit) aren't all the title the site lists most of.
    With `miles` (how far an opening is from home), each title's nearest first, then those whose place isn't known,
    each in the site's order."""
    titles = list(dict.fromkeys(all_alternatives(query)))
    rows: dict[str, list[Listing]] = {}
    for listing in found:
        hit = target_hit(listing.title, titles, strict)
        if hit is not None:
            rows.setdefault(hit, []).append(listing)
    queues = [rows[t] for t in titles if t in rows]
    if miles is not None:
        def nearest(queue: list[Listing]) -> list[Listing]:
            far = [miles(x) for x in queue]
            order = sorted(range(len(queue)), key=lambda i: (far[i] is None, far[i] or 0.0))
            return [queue[i] for i in order]
        queues = [nearest(q) for q in queues]
    return [queue[i] for i in range(max(map(len, queues), default=0)) for queue in queues if i < len(queue)]


# Employers often list just the city ("Chandler (Office)"), so a state also matches its
# main metro areas. Only states the plugin's company list covers need entries.
STATE_CITIES = {
    # (the metro's smaller towns and the state's other cities too, the review of Oct 15: Banner's Buckeye, Sun City
    # and Tolleson postings were dropped as nowhere, a bare town's name saying nothing without them)
    "AZ": ["phoenix", "chandler", "tempe", "mesa", "scottsdale", "gilbert", "glendale", "peoria", "tucson",
           "goodyear", "surprise", "avondale", "casa grande", "queen creek", "maricopa", "buckeye", "tolleson",
           "sun city", "sun city west", "litchfield park", "fountain hills", "paradise valley",
           "cave creek", "carefree", "anthem", "laveen", "ahwatukee", "apache junction", "san tan valley",
           "gold canyon", "el mirage", "youngtown", "wickenburg", "coolidge", "eloy", "prescott", "prescott valley",
           "flagstaff", "yuma", "sierra vista", "lake havasu city", "kingman", "bullhead city", "sedona", "show low",
           "oro valley", "marana", "sahuarita", "green valley", "chino valley", "camp verde"],
           # (not Nogales: Avnet's Workday lists "Nogales, Sonora, Mexico"; its Arizona namesake says "Nogales, AZ")
    # (the Las Vegas valley's towns and the state's other cities: a search there, Oct 2026)
    # (not the valley's Paradise, Enterprise, Spring Valley, Whitney or Winchester, nor Jean or Minden: places abroad,
    # or Arizona's Paradise Valley, share their names, and postings there say "Las Vegas")
    "NV": ["las vegas", "north las vegas", "henderson", "summerlin", "boulder city", "mesquite", "pahrump", "laughlin",
           "primm", "reno", "sparks", "carson city", "elko", "fernley", "fallon"],
}


_AREA_WORDS = {"greater", "metro", "metropolitan", "area", "region", "valley"}  # "Greater Phoenix", "Phoenix area"
IN_STATE = "in:"  # a term "in:az": the area is in that state (never matched as words: norm drops ":")


# State names, longest first: "west virginia" before "virginia"
_STATE_WORDS = sorted(((code, norm(name).split()) for code, name in US_STATES.items()), key=lambda c: -len(c[1]))


def _trailing_state(words: list[str], leading_ok: bool = False) -> tuple[str | None, list[str]]:
    """A state after the place: 'phoenix az' -> ('AZ', ['phoenix']); 'tempe arizona' -> ('AZ',
    ['tempe']); with leading_ok, before it too: 'arizona phoenix area' -> ('AZ', ['phoenix',
    'area']). Else (None, words): "Kansas City" and "Arizona City" are places of their own,
    and a state named whole ("West Virginia") is read as itself, not as Virginia after "West"."""
    if any(words == n for _, n in _STATE_WORDS):
        return None, words
    if len(words) > 1 and words[-1].upper() in US_STATES:
        return words[-1].upper(), words[:-1]
    for code, n in _STATE_WORDS:
        if len(words) > len(n) and words[-len(n):] == n:
            return code, words[:-len(n)]
    for code, n in _STATE_WORDS if leading_ok else ():
        if len(words) > len(n) and words[:len(n)] == n:
            return code, words[len(n):]
    return None, words


def location_terms(location: str | None) -> list[str]:
    """'AZ' -> ['az', 'arizona', 'phoenix', 'chandler', ...]; 'Phoenix|Chandler' -> ['phoenix',
    'chandler', 'in:az'] (cities of one state: another state's Phoenix isn't the area).
    'Phoenix AZ', 'Phoenix, AZ 85001' and 'Greater Phoenix' are read as a person means them."""
    if not location:
        return []
    terms: list[str] = []
    states: set[str] = set()
    for part in re.split(r"\s*[|,;]\s*", location):
        words = [w for w in norm(part).split() if not w.isdigit()]  # "AZ 85001": a ZIP code is no place
        # a state first only when set apart: "Arizona (Phoenix area)", "Arizona - Phoenix"
        state, words = _trailing_state(words, leading_ok=bool(re.match(r"^\s*[A-Za-z ]+\s*[(\-\u2013:]", part)))
        words = [w for w in words if w not in _AREA_WORDS] or words
        n = " ".join(words)
        if n:
            terms.append(n)
            if n.upper() in US_STATES:
                state = state or n.upper()
            for code, name in US_STATES.items():
                if n == norm(name):
                    state = state or code
        if state:
            states.add(state)
            terms += [state.lower(), norm(US_STATES[state]), *STATE_CITIES.get(state, [])]
    if not states:
        # only cities: the state they're all in, when the plugin knows it
        cities = {t for t in terms}
        home = {code for code, names in STATE_CITIES.items() if cities and cities <= set(names)}
        terms += [IN_STATE + code.lower() for code in home]
    return list(dict.fromkeys(terms))


# Words that say where a job is only as "the US", "anywhere" or "several places": a listing
# with nothing else ("US - Multiple Locations", "Remote - US (Field Based)") could be done
# from the area, and is flagged rather than dropped
_BROAD_WORDS = {"us", "usa", "u", "s", "a", "united", "states", "of", "america", "north", "nationwide", "anywhere",
                "in", "the", "multiple", "various", "several", "locations", "location", "field", "based", "home",
                "remote", "travel", "traveling", "travelling", "virtual", "telecommute", "work", "from", "and", "or",
                "any", "all", "hybrid", "mobile", "more"}


_WORDLIKE_CODES = {"IN", "OR", "ME", "OK", "HI", "OH", "DE", "PA", "MA", "AL", "CO", "LA", "ID", "MI", "MO", "MS",
                   "GA", "NE", "AR", "MT"}


_STATE_NAMES = {code: norm(name) for code, name in US_STATES.items()}  # (each state's name as norm() writes it)


def _states_named(text: str) -> set[str]:
    """US states a place names: a capitalised code ("Peoria, IL", "US-AZ-Chandler") or the
    state's name ("Peoria, Illinois")."""
    text = text or ""
    found = set()
    for m in re.finditer(r"(?<![^\s,;/|(\-])([A-Z]{2})(?![^\s,;/|).\-])", text):
        code = m.group(1)
        if code not in US_STATES:
            continue
        if code in _WORDLIKE_CODES:
            # in capitals, "IN" and "OR" are words too ("CHANDLER - WORK IN OFFICE"): a state only
            # after a comma or dash ("Indianapolis, IN", "US-IN-"), or ending the place ("Portland OR 97201")
            before, after = text[:m.start()].rstrip(), text[m.end():].lstrip()
            if not (before.endswith((",", "-", "(", "/", "|", ";")) or not after
                    or after[:1] in ",;)|/" or after[:1].isdigit()):
                continue
        found.add(code)
    padded = f" {norm(text)} "
    found |= {code for code, said in _STATE_NAMES.items() if f" {said} " in padded}
    return found


def location_matches(text: str, terms: list[str]) -> bool | None:
    """True/False, or None when the listing is too broad to tell ("3 Locations", "Remote - US")."""
    if not terms:
        return True
    wanted = _area_states(terms)
    # Each place of a listing that names several on its own: "Austin, TX; Chandler" is in the
    # area by its Chandler, though Texas is named and Arizona isn't
    for place in re.split(r"\s*(?:[;|/]|\bor\b|\band\b)\s*", text or ""):
        named = _states_named(place)
        if wanted and named and not named & wanted:
            continue  # another state's Peoria or Glendale: the city name alone isn't the area
        padded = f" {norm(place)} "
        if any(f" {t} " in padded for t in terms):
            return True
    n = norm(text)
    if not n or re.search(r"\+\d+ more\b", n):  # "Greensboro, NC (+3 more)": the others could be here
        return None
    named = _states_named(text)
    if wanted and named and not named & wanted:
        return False  # "OR", "Austin, TX": another state, and none of the area's places
    # "Remote - US" could be done from anywhere; "Remote, Japan" can't
    return None if all(w in _BROAD_WORDS or w.isdigit() for w in n.split()) else False


# --------------------------------------------------------------------- per-ATS
# Each searcher takes (client, config value, query, how many to fetch, location terms).


def _workday_location_facets(facets: Any, terms: list[str]) -> dict[str, list[str]] | None:
    """Pick the location facet values (Workday's own location filter) that match the terms.
    Returns {facetParameter: [ids]} for the parameter that names the area's state itself ("Arizona",
    "US-AZ": every town, however small), else the one covering the most postings; {} when
    the site has location values but none in the area, and None when it has none at all."""
    found: dict[str, list[tuple[str, int, str]]] = {}
    any_location = False

    def walk(items: Any, param: str | None) -> None:
        nonlocal any_location
        for item in items or []:
            if not isinstance(item, dict):
                continue
            p = item.get("facetParameter") or param
            if (p and "id" in item and "descriptor" in item
                    and re.search(r"location|country|state|city|region", p, re.I)):
                # countries alone say nothing of which city a "2 Locations" job is in
                any_location = any_location or not re.search(r"country", p, re.I)
                if location_matches(str(item["descriptor"]), terms) is True:
                    found.setdefault(p, []).append((str(item["id"]), int(item.get("count") or 0),
                                                    str(item["descriptor"])))
            if item.get("values"):
                walk(item["values"], p)

    walk(facets, None)
    if not found:
        return {} if any_location else None
    # (the state's own value over its cities: a town list counts a multi-site posting under each town and leaves out
    # the towns the plugin doesn't name, so at Banner its locationHierarchy1 (Ahwatukee, Anthem, Buckeye, ...; 1,250)
    # beat its locationHierarchy2 ("Arizona", 1,033), and Ajo's, Page's and Tonopah's postings were never fetched:
    # the review of Oct 15. Among several parameters naming the state, the one whose state values count the most)
    states = _area_states(terms)
    statewide = [p for p in found if any(_names_a_state(d, states) for _, _, d in found[p])]
    if statewide:
        best = max(statewide, key=lambda p: sum(c for _, c, d in found[p] if _names_a_state(d, states)))
    else:
        best = max(found, key=lambda p: sum(c for _, c, _ in found[p]))
    return {best: [i for i, _, _ in found[best]]}


def _values_name_area(facets: Any, chosen: dict[str, list[str]], terms: list[str]) -> bool:
    """Whether every facet value applied names the area's state ("Arizona", "Chandler, AZ"): then each posting the
    filter finds is in the area, however the site names its place. A bare town's value ("Peoria") says nothing of
    the state, so its postings keep their own check (a national employer's Peoria may be Illinois': the review's)."""
    states = _area_states(terms)
    ids = {i for values in chosen.values() for i in values}
    names: list[str] = []

    def walk(items: Any) -> None:
        for item in items or []:
            if isinstance(item, dict):
                if str(item.get("id")) in ids and "descriptor" in item:
                    names.append(str(item["descriptor"]))
                walk(item.get("values"))

    walk(facets)
    return bool(states and names and all(_names_a_state(d, states) or _states_named(d) & states for d in names))


def _area_states(terms: list[str]) -> set[str]:
    """The states the area's terms name ("az", or "in:az" for a list of cities)."""
    return ({t.upper() for t in terms if t.upper() in US_STATES}
            | {t[len(IN_STATE):].upper() for t in terms if t.startswith(IN_STATE)})


def _names_a_state(descriptor: str, states: set[str]) -> bool:
    """Whether a facet value is one of the states itself: "Arizona", "AZ", "US-AZ", "Arizona, United States",
    "United States of America - Arizona" (every state facet seen live says a bare "Arizona")."""
    n = norm(descriptor)
    country = r"(?:u s a?|us|usa|united states(?: of america)?)"
    for code in states:
        names = rf"(?:{code.lower()}|{re.escape(norm(US_STATES[code]))})"
        if re.fullmatch(rf"(?:{country}\s+)?{names}(?:\s+{country})?(?:\s+{code.lower()})?", n):
            return True
    return False


def _facet_count(facets: Any, chosen: dict[str, list[str]]) -> int:
    """How many openings a site's facets count under the chosen values."""
    ids = {i for values in chosen.values() for i in values}
    total = 0
    for item in facets or []:
        if isinstance(item, dict):
            if str(item.get("id")) in ids:
                total += int(item.get("count") or 0)
            total += _facet_count(item.get("values"), chosen)
    return total


# A Workday site whose own place filter counts no more openings than this for each title asked for (a page of them) is
# read once with no title, its titles matched here: never more pages than the one request a title that finds nothing
# there costs. A site with more is asked by title
WORKDAY_WHOLE = 20


def _all_states(facets: Any, chosen: dict[str, list[str]], terms: list[str]) -> bool:
    """Whether every facet value applied is one of the area's states itself ("Arizona"), never a town of it."""
    states = _area_states(terms)
    ids = {i for values in chosen.values() for i in values}
    names: list[str] = []

    def walk(items: Any) -> None:
        for item in items or []:
            if isinstance(item, dict):
                if str(item.get("id")) in ids and "descriptor" in item:
                    names.append(str(item["descriptor"]))
                walk(item.get("values"))

    walk(facets)
    return bool(states and names and all(_names_a_state(d, states) for d in names))


async def _workday_find(page: Callable[[int, dict[str, list[str]], str], Awaitable[dict[str, Any]]], key: str,
                        terms: list[str], text: str = "", sure: bool = False,
                        others: bool = False) -> dict[str, Any]:
    """How a site is asked for the place: {"applied": its place filter ({} for none), "named": every value of it names
    the area's state, "nowhere": it lists places and none is in the area, "first": a first page already read (under
    `text`; None where there's none), "shared": it holds for any title, "total": what the filter counts}. With `text`
    (a search of one or two titles), the lookup asks under it, so its answer is that title's first page. Only a filter
    that names the state itself (or a site with none) is kept a week (as the fact `key`, with what it counts for no
    title): a list of towns is only the towns with openings that day, and "none in the area" only that day's. A kept
    one is used at once; an empty answer, a 400 or a 422 to it looks it up again. `sure`: an empty answer to `text` is
    only that title's (another is still to be asked), so nothing is looked up for it, and it isn't "shared": the next
    title asks for itself. `others`: the titles before this one found nothing under the kept filter either, so an empty
    answer to this one too has it looked up with no title, for all of them: the site's own is then the same (the
    titles have nothing there), or another."""
    facts = _FACTS.get()
    kept = facts.get(key) if facts else None
    data: dict[str, Any] | None = None
    found_empty: tuple[dict[str, list[str]], dict[str, Any]] | None = None  # (the kept filter's answer with none)
    title = text
    if isinstance(kept, dict) and isinstance(kept.get("applied"), dict):
        if not kept["applied"]:
            return {"applied": {}, "named": False, "nowhere": False, "first": None, "text": "", "shared": True,
                    "total": 0}
        named = bool(kept.get("named"))
        try:
            data = await page(0, kept["applied"], text)
        except SearchError as e:
            if e.status not in (400, 422):
                raise
        else:
            total = int(data.get("total") or 0)
            if (gave := bool(data.get("jobPostings") or total)) or sure and text:
                if facts and not text and total != kept.get("total"):
                    facts.put(key, {**kept, "total": total})  # (it works: kept for a week from now)
                return {"applied": kept["applied"], "named": named, "nowhere": False, "first": data, "text": text,
                        "shared": gave, "total": total, "doubted": not gave}
            found_empty = (kept["applied"], data)
        assert facts is not None
        facts.forget(key)
        if others:
            text = ""
    first = await page(0, {}, text)
    applied: dict[str, list[str]] = {}
    named = nowhere = False
    data = None
    total = 0
    if first.get("facets"):
        # Use the site's own location filter when one of its values names the area;
        # otherwise scan unfiltered results and filter them afterwards.
        match = _workday_location_facets(first["facets"], terms)
        if match and title and not text and found_empty and found_empty[0] == match:
            if facts:
                facts.put(key, kept)  # (still the site's own: the titles have nothing there)
            return {"applied": match, "named": bool((kept or {}).get("named")), "nowhere": False,
                    "first": found_empty[1], "text": title, "shared": True, "total": 0}
        if match:
            filtered = (found_empty[1] if found_empty and found_empty[0] == match and text == title
                        else await page(0, match, text))
            # Brooks Automation's (Oct 2026) counts an opening at "Remote - Arizona" but finds none
            # there, its first place being "Remote - US": then read them all and check here
            if (int(filtered.get("total") or 0) or filtered.get("jobPostings")
                    or not _facet_count(first["facets"], match)):
                named = _values_name_area(first["facets"], match, terms)
                applied, data, total = match, filtered, int(filtered.get("total") or 0)
        # The filter lists every place these results are in. If none is in the area,
        # neither is any "3 Locations" job.
        nowhere = match == {}
    lasting = _all_states(first.get("facets"), applied, terms) if applied else not nowhere
    # (that a site has no filter for the place is kept only from an answer that lists openings and no such place: an
    # empty one, or a filter that counts openings and finds none, may be that moment's alone)
    if facts and lasting and (applied or first.get("total") and _workday_location_facets(
            first.get("facets"), terms) is None):
        facts.put(key, {"applied": applied, "named": named, "total": None if text else total})
    if text and not applied:
        data = first  # (nothing to filter by: the title's own first page)
    # (a filter found with no title holds for every title; one found under a title, only where it's the whole state. A
    # title that finds nothing anywhere lists no places, and says nothing of the site)
    return {"applied": applied, "named": named, "nowhere": nowhere, "first": data, "text": text,
            "shared": not text or lasting and bool(applied or first.get("total")), "total": total}


async def _workday(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    if isinstance(cfg, list):  # an employer with more than one site (PwC's experienced and entry-level ones)
        found: list[Listing] = []  # (keep_listings caps them all at the limit)
        failed: list[Exception] = []
        for site_url in cfg:
            try:
                found += await _workday(client, site_url, query, limit, terms)
            except NoPlaceFilter:  # (all its sites are then asked by title)
                raise
            except Exception as e:  # one site down still leaves the other's openings
                failed.append(e)
                if getattr(e, "status", None) in REFUSED:
                    _turned_away(e)
        if failed and not found:
            raise failed[0]
        return found
    parts = workday_parts(str(cfg).rstrip("/") + "/")
    if not parts:
        raise SearchError(f"Not a Workday site URL: {cfg}")
    host, tenant, site = parts["host"], parts["tenant"], parts["site"]
    cxs = f"https://{host}/wday/cxs/{tenant}/{site}"
    api = f"{cxs}/jobs"
    # myworkdaysite.com addresses carry the tenant: /recruiting/<tenant>/<site>/job/...
    base = f"https://{host}/recruiting/{tenant}/{site}" if "myworkdaysite.com" in host else f"https://{host}/{site}"

    async def page(offset: int, facets: dict[str, list[str]], text: str = query) -> dict[str, Any]:
        body = {"appliedFacets": facets, "limit": WORKDAY_PAGE, "offset": offset, "searchText": text}
        r = await _send(client, "POST", api, json=body, headers={"Accept": "application/json"})
        _raise_for(r, api)
        return _json(r, api)

    notes = _NOTES.get()
    if notes is None:
        notes = {}
    applied: dict[str, list[str]] = {}
    nowhere_near = named_area = whole = False
    text = query
    missed: list[str] = []  # (the titles before this one, answered by a kept filter that no longer finds anything)
    data: dict[str, Any] | None = None
    if not terms or ONE_TRY.get():  # (Add an employer's test search: one request a wording, as before)
        data = await page(0, {})
        if terms and data.get("facets"):
            match = _workday_location_facets(data["facets"], terms)
            if match:
                filtered = await page(0, match)
                if (int(filtered.get("total") or 0) or filtered.get("jobPostings")
                        or not _facet_count(data["facets"], match)):
                    named_area = _values_name_area(data["facets"], match, terms)
                    applied, data = match, filtered
            nowhere_near = match == {}
    else:
        # one or two titles are asked for by name in the lookup itself, as they always were: no request for it alone.
        # So is every title of a site that had nothing in the area the last time (kept a week): the same requests
        # as ever, and each answer still lists its own places, so an opening put up there since is found today
        # And of one whose kept filter counted more there than is read whole. A title that finds nothing under a filter
        # kept is believed while another follows; when the last of them finds nothing either, the filter is looked up
        # once for all, and where it has changed each is asked again
        facts, nothing = _FACTS.get(), f"workday-nowhere|{api}|{json.dumps(sorted(terms))}"
        titles, key = int(notes.get("titles") or 1), f"workday|{api}|{json.dumps(sorted(terms))}"
        few = WORKDAY_WHOLE * min(titles, MAX_ALTERNATIVES)
        kept = facts.get(key) if facts else None
        many = isinstance(kept, dict) and int(kept.get("total") or 0) > few
        lookup = query if titles <= 2 or many or facts and facts.get(nothing) else ""
        before = state = notes.get(api)
        if state is None or not state["shared"] and state["text"] != lookup:
            empty = before.get("empty") or [] if before else []
            state = notes[api] = await _workday_find(page, key, terms, lookup, bool(notes.get("more")), bool(empty))
            if state.get("doubted"):
                state["empty"] = [*empty, lookup]
            elif before and state["applied"] != before["applied"] and not state["nowhere"]:
                missed = empty
            if facts and state["applied"]:
                facts.forget(nothing)
            elif facts and state["nowhere"] and not lookup:
                facts.put(nothing, True)
        if state.get("read"):  # (an earlier wording read every opening the filter counts)
            return []
        if gave_up := state.get("failed"):  # (that read failed: not asked again for each of the other wordings)
            raise gave_up
        applied, named_area, nowhere_near = state["applied"], state["named"], state["nowhere"]
        whole = bool(applied) and (_ONCE.get() or not lookup and state["total"] <= few)
        if whole or not text:
            text = ""
        if state["text"] == text:
            data = state["first"]
    if _ONCE.get() and not applied:  # (asked for everything, by place: never read from anywhere in the country)
        raise NoPlaceFilter(f"{api} has no filter for {' or '.join(terms)}")
    if data is None:
        data = await page(0, applied, text)
    if text and not applied and data.get("facets") and _workday_location_facets(data["facets"], terms) == {}:
        nowhere_near = True  # (this title's own answer lists its places, none in the area)
    so_far = _SO_FAR.get()
    total = int(data.get("total") or 0)  # only the first page carries the total
    if applied:
        _counted(total)
    every = whole and not _ONCE.get()  # (all of them: ranked before the few an employer keeps are taken)
    out: list[Listing] = []
    offset = 0
    while True:
        postings = data.get("jobPostings") or []
        for p in postings:
            if not p.get("externalPath") or not p.get("title"):
                continue  # not a posting (Analog Devices' answer had one with neither)
            where = str(p.get("locationsText") or "") or _workday_path_place(p.get("externalPath") or "")
            if nowhere_near and _SITE_COUNT.fullmatch(where.strip()):
                continue  # "3 Locations", none of them in the area (a "Remote - US" job could be done from it)
            out.append(Listing(
                company="", title=p.get("title", ""), url=f"{base}{p.get('externalPath') or ''}",
                location=where, posted=str(p.get("postedOn") or ""),
                external_id=(p.get("bulletFields") or [""])[0], ats="workday", in_area=named_area,
                **said_workplace(p.get("remoteType")),  # ("Hybrid", "Remote": a tenant's field, where it has it)
            ))
            if so_far is not None:
                so_far.append(out[-1])
        offset += WORKDAY_PAGE
        if not postings or not every and len(out) >= limit or offset >= total or ONE_TRY.get():
            break  # (Add an employer's test search reads the first page of each wording only)
        try:
            data = await page(offset, applied, text)
        except Exception as e:
            if not every:
                raise
            notes[api]["failed"] = e
            if getattr(e, "status", None) in REFUSED:
                _turned_away(e)
            if not out or int(notes.get("titles") or 1) < 2:
                raise
            break  # (what was read is listed, and the next wording reports the failure)
    if every:
        notes[api]["read"] = "failed" not in notes[api]
    else:
        out = out[:limit]
    # (found by the site's own filter with the area's state named: in it, however it names the place)
    for listing in out:
        listing.in_area = named_area
    if not ONE_TRY.get():  # (a count needs no places: Add an employer sends one request a wording)
        ranked, most = _to_be_kept(out, terms, bool(applied))
        await _workday_places(client, cxs, base, ranked, terms, in_area=bool(applied), most=most)
    for title in missed:
        if not notes.get("refused"):
            out += await _workday(client, cfg, title, limit, terms)
    return out


def _to_be_kept(listings: list[Listing], terms: list[str], there: bool = False) -> tuple[list[Listing], int | None]:
    """`listings` that may be kept (_WANTED), best first, and how many of them the search will keep (None: all). Only
    their places are worth a request, and where the site's own filter found them in the area (`there`), only those of
    one of the titles or near one: any other is kept as it is listed. All of them where nothing says which."""
    wanted = _WANTED.get()
    if wanted is None:
        return listings, None
    most, rank = wanted
    ranked = [(r, i, x) for i, x in enumerate(listings) if (r := rank(x)) is not None and not (there and r > 1)
              and (x.in_area or _SITE_COUNT.fullmatch(x.location.strip()) or location_matches(x.location, terms)
                   is not False)]
    return [x for _, _, x in sorted(ranked, key=lambda r: r[:2])], most


WORKDAY_PLACE_PAGES = 20  # multi-site postings read for their places, per search
# The places of the postings a search_companies run has read, by the posting's call: a posting
# its next wording finds again isn't read again (the "7 Locations" ones turn up under most wordings)
_PLACES_READ: contextvars.ContextVar[dict[str, list[str]] | None] = contextvars.ContextVar("places_read", default=None)


def _workday_path_place(path: str) -> str:
    """A posting's place from its address, for a site whose search gives none (HonorHealth's,
    live, Oct 2026: "/job/Deer-Valley---19829-N-27th-Ave-Phoenix-AZ-85027/Technician-II_JR12190"
    is "Deer Valley - 19829 N 27th Ave Phoenix, AZ 85027"). Only an address with a place part:
    "/job/Engineering-Technician_REQ-13292" has none."""
    parts = path.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "job":
        return ""
    # "---" parts a name from its address
    place = re.sub(r"-{2,}", "\0", parts[1]).replace("-", " ").replace("\0", " - ")
    place = re.sub(r"\s+", " ", place).strip()
    return re.sub(r" ([A-Z]{2})( \d{5})?$", r", \1\2", place)


_SITE_COUNT = re.compile(r"\d+ locations?", re.I)  # how Workday lists a multi-site posting


async def _workday_places(client: httpx.AsyncClient, cxs: str, base: str, listings: list[Listing],
                          terms: list[str], in_area: bool, most: int | None = None) -> None:
    """Workday lists a posting with several places as "7 Locations", and the odd one with
    none. Read those postings' places (the ones in the area first), so the location filter
    and the ranking see where they are. A posting the site's own location filter found is
    in the area: its places only replace "7 Locations" when they show that too. `listings`
    are best first: read until `most` of them will be kept (one read as elsewhere is dropped,
    so the next is read), WORKDAY_PLACE_PAGES reads at most."""
    sem = asyncio.Semaphore(4)
    known = _PLACES_READ.get()  # read for an earlier wording of this search, if any
    notes = _NOTES.get() or {}

    async def one(listing: Listing) -> None:
        url = cxs + listing.url[len(base):]  # the posting's own call: /wday/cxs/<tenant>/<site>/job/...
        if known is not None and url in known:
            places = list(known[url])
        else:
            async with sem:
                if notes.get("refused"):  # (the site refused one: none of its others is asked for)
                    return
                try:
                    r = await _send(client, "GET", url, headers={"Accept": "application/json"})
                    _raise_for(r, url)
                    info = _json(r, url).get("jobPostingInfo") or {}
                except Exception as e:  # an unreadable posting stays "check the posting" (and is tried again)
                    if getattr(e, "status", None) in REFUSED:
                        _turned_away(e)
                        notes["listed"] = True  # (its lists had answered: an hourly employer's answer is kept as ever)
                    return
            places = [str(x).strip() for x in [info.get("location"), *(info.get("additionalLocations") or [])] if x]
            places = list(dict.fromkeys(x for x in places if x))
            # an empty "location", with the place in the requisition's ("TX - Burnet": Entegris, live, Oct 2026)
            if not places:
                req = (info.get("jobRequisitionLocation") or {}).get("descriptor")
                places = [str(req).strip()] if req and str(req).strip() else []
            if known is not None:
                known[url] = list(places)
        places.sort(key=lambda x: location_matches(x, terms) is not True)
        where = "; ".join(places)
        if where and not (in_area and location_matches(where, terms) is not True):
            listing.location = where

    def unplaced(x: Listing) -> bool:
        return x.url.startswith(base + "/") and (not x.location.strip()
                                                 or bool(_SITE_COUNT.fullmatch(x.location.strip())))

    queue, reads, kept = list(listings), 0, 0
    while queue and reads < WORKDAY_PLACE_PAGES and (most is None or kept < most) and not notes.get("refused"):
        batch: list[Listing] = []
        while queue and reads + len(batch) < WORKDAY_PLACE_PAGES and (most is None or kept + len(batch) < most):
            listing = queue.pop(0)
            if unplaced(listing):
                batch.append(listing)
            else:
                kept += 1
        await asyncio.gather(*(one(x) for x in batch))
        reads += len(batch)
        kept += sum(x.in_area or location_matches(x.location, terms) is not False for x in batch)


async def _greenhouse(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    api = f"https://boards-api.greenhouse.io/v1/boards/{cfg}/jobs"
    r = await _send(client, "GET", api)
    _raise_for(r, api)
    out = []
    for j in _json(r, api).get("jobs", []):
        if not title_matches(j.get("title", ""), query):
            continue
        hosted = f"https://job-boards.greenhouse.io/{cfg}/jobs/{j.get('id')}"
        own = j.get("absolute_url") or ""
        out.append(Listing(
            company="", title=j.get("title", ""), url=hosted, company_url=own if own != hosted else "",
            location=(j.get("location") or {}).get("name", ""), posted=j.get("updated_at", ""),
            external_id=str(j.get("requisition_id") or j.get("id") or ""), ats="greenhouse",
        ))
    return out


async def _lever(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    api = f"https://api.lever.co/v0/postings/{cfg}?mode=json"
    r = await _send(client, "GET", api)
    _raise_for(r, api)
    data = _json(r, api)
    if not isinstance(data, list):
        raise SearchError(f"Unexpected Lever response from {api}")
    out = []
    for j in data:
        if not title_matches(j.get("text", ""), query):
            continue
        cats = j.get("categories") or {}
        created = j.get("createdAt")
        out.append(Listing(
            company="", title=j.get("text", ""), url=j.get("hostedUrl", ""), location=cats.get("location") or "",
            posted=posted_date(created),
            external_id=j.get("id", ""), ats="lever",
        ))
    return out


def _eightfold_positions(data: Any) -> list[dict[str, Any]]:
    """Positions from either Eightfold API shape (v2 `positions`, or pcsx `data.positions`)."""
    if isinstance(data, dict):
        for key in ("positions", "results", "jobs"):
            if isinstance(data.get(key), list):
                return [p for p in data[key] if isinstance(p, dict)]
        if isinstance(data.get("data"), (dict, list)):
            return _eightfold_positions(data["data"])
    return []


def _place(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("location") or value.get("displayName") or "")
    return str(value or "")


def parse_eightfold(data: Any, host: str) -> list[Listing]:
    out = []
    for p in _eightfold_positions(data):
        locs = [_place(x) for x in (p.get("locations") or p.get("standardizedLocations") or [p.get("location")])]
        link = p.get("canonicalPositionUrl") or p.get("positionUrl") or p.get("url") or ""
        if link.startswith("/"):
            link = f"https://{host}{link}"
        out.append(Listing(
            company="", title=p.get("name") or p.get("title") or "",
            url=link or f"https://{host}/careers/job/{p.get('id')}",
            location="; ".join(loc for loc in locs if loc),
            external_id=str(p.get("display_job_id") or p.get("displayJobId") or p.get("id") or ""),
            posted=posted_date(p.get("t_create") or p.get("postedTs") or p.get("creationTs")), ats="eightfold",
        ))
    return out


# ------------------------------------------------- Sitecore Discover (ASML), through the browser
SITECORE_LIMIT = 100  # the page asks for 25 at a time; Sitecore answers up to 100 per call
SITECORE_PAGES = 3  # 300 openings per wording; ASML's broadest search here finds about 150


def sitecore_page_url(cfg: dict[str, Any], query: str) -> str:
    """The block's address with the words put in for its `{query}` (replaced as text: never str.format, whose fields
    could ask for a huge padding or an attribute)."""
    return str(cfg["url"]).replace("{query}", quote(query))


def _sitecore_searches(body: Any) -> list[dict[str, Any]]:
    items = ((body or {}).get("widget") or {}).get("items") or [] if isinstance(body, dict) else []
    return [i["search"] for i in items if isinstance(i, dict) and isinstance(i.get("search"), dict)]


def sitecore_wants(body: Any) -> bool:
    """The page's own keyword search, not its facet-only first call."""
    return any((s.get("query") or {}).get("keyphrase") for s in _sitecore_searches(body))


def sitecore_rewrite(body: Any, offset: int = 0) -> Any:
    """Ask for SITECORE_LIMIT results from `offset` instead of the page's first 25."""
    searches = [s for s in _sitecore_searches(body) if (s.get("query") or {}).get("keyphrase")]
    for s in searches:
        s["limit"], s["offset"] = SITECORE_LIMIT, offset
    return body if searches else None


def sitecore_total(data: Any) -> int | None:
    """How many openings the search found in all, when the answer says."""
    widgets = data.get("widgets") or [] if isinstance(data, dict) else []
    totals = [w.get("total_item") for w in widgets if isinstance(w, dict)]
    return next((t for t in totals if isinstance(t, int)), None)


async def sitecore_search(capture: Callable[..., Awaitable[Any]], cfg: dict[str, Any], query: str,
                          found: list[Listing]) -> None:
    """One wording through the site's own search page, SITECORE_LIMIT openings at a time.
    `capture` is BrowserSession.capture_json. Openings go into `found` as each page
    arrives, so a failure keeps the pages before it."""
    for page in range(SITECORE_PAGES):
        offset = page * SITECORE_LIMIT
        data = await capture(sitecore_page_url(cfg, query), cfg.get("api", "/discover/v2/"), want=sitecore_wants,
                             rewrite=lambda body, offset=offset: sitecore_rewrite(body, offset))
        batch = parse_sitecore(data)
        found.extend(batch)
        total = sitecore_total(data)
        if offset + SITECORE_LIMIT >= total if total is not None else len(batch) < SITECORE_LIMIT:
            return


def parse_sitecore(data: Any) -> list[Listing]:
    out = []
    for widget in (data or {}).get("widgets") or []:
        for c in widget.get("content") or []:
            if not isinstance(c, dict) or not c.get("url") or c.get("type", "job_detail_page") != "job_detail_page":
                continue
            place = c.get("job_location") or ", ".join(
                str(x) for x in (c.get("job_city"), c.get("job_state"), c.get("job_country")) if x)
            out.append(Listing(
                company="", title=c.get("name") or "", url=c["url"], location=place,
                posted=str(c.get("job_date_posted") or "")[:10], external_id=str(c.get("job_id") or c.get("id") or ""),
                ats="company_site", employment_type=str(c.get("job_type") or ""),  # (ASML's "Fix" names none)
            ))
    return out


def eightfold_page_url(cfg: dict[str, Any], query: str, location: str | None) -> str:
    """The careers page whose own search call the browser fallback listens for."""
    params = {"query": " ".join(alternatives(query)), "domain": cfg["domain"]}
    states = _area_states(location_terms(location))
    if len(states) == 1:
        params["location"] = f"{US_STATES[next(iter(states))]}, United States"
    elif location and "|" not in location:  # (one place: the page's own filter; several: every place, kept here)
        params["location"] = location.strip()
    return f"https://{cfg['host']}/careers?{urlencode(params)}"


async def _board_page(client: httpx.AsyncClient, url: str) -> str:
    """One page of a board that lists its openings whole (titles are matched here)."""
    r = await _send(client, "GET", url)
    _raise_for(r, url)
    return r.text


def _titled(listings: list[Listing], query: str) -> list[Listing]:
    return [listing for listing in listings if title_matches(listing.title, query)]


def _whole_board(listings: list[Listing], url: str, page: str, shell: str) -> list[Listing]:
    """A board read whole: none on it, on a page without the board's own frame (`shell`, a selector), is what a
    parser that no longer reads its page finds, so it's said, not taken for no openings. On the board's own page,
    none is none (SCREEN's lists one opening some weeks)."""
    if not listings and BeautifulSoup(page, "html.parser").select_one(shell) is None:
        raise SearchError(f"No job list from {url} (neither openings nor the board's own page)")
    return listings


async def _applicantstack(client: httpx.AsyncClient, cfg: Any, query: str, limit: int,
                          terms: list[str]) -> list[Listing]:
    """ApplicantStack boards (SCREEN SPE USA) list every opening on one page, each with
    its location."""
    base = f"https://{cfg}.applicantstack.com"
    url = f"{base}/x/openings"
    page = await _board_page(client, url)
    return _titled(_whole_board(parse_applicantstack(page, base), url, page, "#ascontent"), query)


def parse_applicantstack(html: str, base: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    out: list[Listing] = []
    seen: set[str] = set()
    for a in soup.select('a[href*="/x/detail/"]'):
        url = urljoin(base + "/", str(a["href"]))
        title = a.get_text(" ", strip=True)
        if not title or url in seen:
            continue
        seen.add(url)
        row = a.find_parent("tr")  # a table: Job Title, Location
        cells = [td.get_text(" ", strip=True) for td in row.find_all("td") if td.find("a") is None] if row else []
        out.append(Listing(company="", title=title, url=url, location=next((c for c in cells if c), ""),
                           external_id=url.rstrip("/").rsplit("/", 1)[-1], ats="applicantstack"))
    return out


# result pages read per search (20 openings each): a national portal's Arizona ones are often past the first
ICIMS_PAGES = 4
# iCIMS portals' location filter names a state by iCIMS's own number, the same on every portal
# (Aerotek's, TEKsystems', Allegis Group's, Schwab's, GDMS's and Daifuku's, live, Oct 2026)
ICIMS_STATES = {
    "AL": 12782, "AK": 12783, "AZ": 12784, "AR": 12785, "CA": 12789, "CO": 12790, "CT": 12791, "DE": 12792,
    "FL": 12793, "GA": 12794, "HI": 12795, "ID": 12796, "IL": 12797, "IN": 12798, "IA": 12799, "KS": 12800,
    "KY": 12801, "LA": 12802, "ME": 12803, "MD": 12804, "MA": 12805, "MI": 12806, "MN": 12807, "MS": 12808,
    "MO": 12809, "MT": 12810, "NE": 12811, "NV": 12812, "NH": 12813, "NJ": 12814, "NM": 12815, "NY": 12816,
    "NC": 12817, "ND": 12818, "OH": 12819, "OK": 12820, "OR": 12821, "PA": 12822, "RI": 12823, "SC": 12824,
    "SD": 12825, "TN": 12826, "TX": 12827, "UT": 12828, "VT": 12829, "VA": 12830, "WA": 12831, "DC": 12832,
    "WV": 12833, "WI": 12834, "WY": 12835,
}
ICIMS_FRAME = "#icims_content_iframe"  # where a portal's search page draws its openings


def icims_page_url(cfg: Any, query: str, page: int = 0, state: str | None = None) -> str:
    where = {"searchLocation": f"-{ICIMS_STATES[state]}-"} if state in ICIMS_STATES else {}
    return f"https://{cfg}.icims.com/jobs/search?" + urlencode(
        {"ss": "1", "searchKeyword": query, "in_iframe": "1", **where, **({"pr": str(page)} if page else {})})


def icims_state(terms: list[str]) -> str | None:
    """The one state a search's place is in, for an iCIMS portal's own location filter (a
    national portal's Arizona openings are then a page or two, not six): None for anywhere,
    places in several states, or a place that could be remote ("Phoenix | Remote")."""
    if any(all(w in _BROAD_WORDS for w in t.split()) for t in terms
           if not t.startswith(IN_STATE) and t.upper() not in US_STATES):  # (Indiana's "in", Oregon's "or")
        return None
    states = {t.upper() for t in terms if t.upper() in US_STATES}
    states |= {t[len(IN_STATE):].upper() for t in terms if t.startswith(IN_STATE)}
    return states.pop() if len(states) == 1 else None


def _icims_last_page(html: str) -> int:
    """The last result page a search's page links go to (pr=0 is the first)."""
    return max((int(n) for n in re.findall(r"[?&](?:amp;)?pr=(\d+)", html)), default=0)


async def icims_search(frames_html: Callable[[str], Awaitable[list[str]]], cfg: Any, query: str,
                       found: list[Listing], state: str | None = None) -> None:
    """iCIMS portals (Daifuku America) answer plain requests with HTTP 405, so the search
    page is read in the browser. The openings are drawn inside the portal's frame, each
    with its location and posting date, 20 to a page: the first ICIMS_PAGES pages are read,
    of the openings in `state` when one is given."""
    base = f"https://{cfg}.icims.com"
    last = 0
    for page in range(ICIMS_PAGES):
        if page > last:
            break
        try:
            docs = await frames_html(icims_page_url(cfg, query, page, state))
        except Exception:
            if not page:
                raise
            break  # a later page that won't load ends the reading; what's found stands
        for doc in docs:
            found.extend(parse_icims(doc, base, state))
            last = max(last, _icims_last_page(doc))


_ICIMS_PLACE = re.compile(r"^(job )?locations?$", re.I)  # not "Location Type", "Remote Location Eligible"


def _icims_detail_place(row: Any) -> str:
    """The place among a row's details: the one named "Location" (read out to screen readers
    as "Location : Location")."""
    for tag in row.select(".iCIMS_JobHeaderTag"):
        name, value = tag.select_one("dt"), tag.select_one("dd")
        words = [w.strip() for w in name.get_text(" ", strip=True).split(":")] if name is not None else []
        if value is not None and words and all(_ICIMS_PLACE.match(w) for w in words if w):
            return value.get_text(" ", strip=True)
    return ""


_ICIMS_IMPRESSIONS = re.compile(r"\bvar\s+jobImpressions\s*=\s*(?=\[)")


def _icims_impression_places(page: str) -> dict[str, str]:
    """The places a portal's page lists for its own counting ("var jobImpressions = [...]"),
    by job number: Fujifilm's rows show no place, but this says "Mesa, AZ" (Oct 2026). Only
    an opening's first place: parse_icims adds the state the portal's filter found it in."""
    m = _ICIMS_IMPRESSIONS.search(page)
    try:
        items, _ = json.JSONDecoder().raw_decode(page, m.end()) if m else ([], 0)
    except ValueError:
        return {}
    places: dict[str, str] = {}
    for item in items if isinstance(items, list) else []:
        where = item.get("location") if isinstance(item, dict) else None
        if isinstance(where, dict) and item.get("idRaw"):
            parts = [str(where.get(k) or "").strip() for k in ("city", "state")]
            if any(parts):
                places[str(item["idRaw"])] = ", ".join(x for x in parts if x)
    return places


def parse_icims(html: str, base: str, state: str | None = None) -> list[Listing]:
    """The openings on a portal's results page. `state`: the one the portal's own filter was
    asked for, which a row placed only by the page's counting is in, whatever its first place."""
    soup = BeautifulSoup(html, "html.parser")
    out: list[Listing] = []
    seen: set[str] = set()
    counted: dict[str, str] | None = None  # read when a row shows no place
    for a in soup.select('a[href*="/jobs/"]'):
        m = re.search(r"/jobs/(\d+)/[^/?#]+/job", str(a.get("href") or ""))
        if not m:
            continue
        url = urljoin(base + "/", str(a["href"]).split("?")[0])  # the full page, not the frame's copy
        if url in seen:
            continue
        seen.add(url)
        heading = a.find(["h2", "h3", "h4"])
        for label in a.select(".sr-only, .field-label"):  # "External Title", read out to screen readers
            label.decompose()
        title = (heading or a).get_text(" ", strip=True) or re.sub(r"^\d+\s*-\s*", "", str(a.get("title") or ""))
        row = a.find_parent(class_="row")
        location = posted = ""
        if row is not None:
            left = row.select_one(".header.left")  # Job Locations: US-AZ-Chandler
            if left is not None:
                location = " ".join(s.get_text(" ", strip=True) for s in left.find_all("span", recursive=False)
                                    if "sr-only" not in (s.get("class") or []))
            if not location.strip():  # or among the row's details (Aerotek's): Location: US-WI-Stoughton
                location = _icims_detail_place(row)
            when = row.select_one(".header.right span[title]")  # Posted Date: 9/24/2026 6:18 PM
            if when is not None:
                d = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(when["title"]))
                posted = f"{d.group(3)}-{int(d.group(1)):02d}-{int(d.group(2)):02d}" if d else ""
        if not location.strip():
            counted = _icims_impression_places(html) if counted is None else counted
            location = counted.get(m.group(1), "")
            if state and location_matches(location, location_terms(state)) is not True:
                location = f"{location}; {state}" if location else ""  # its first place only
        out.append(Listing(company="", title=title, url=url, location=location.strip(), posted=posted,
                           external_id=m.group(1), ats="icims",
                           # ("Location Type: Onsite", "Remote Location Eligible: Yes" among its details)
                           **(wplace.fields(*icims_workplace(row)) if row is not None else {})))
    return out



_REMOTEISH = re.compile(r"\b(remote|telework|virtual|statewide|various|multiple)\b", re.I)


# ----------------------------------------------------------------- Taleo career sections (Kforce)
TALEO_PAGES = 4  # pages per wording; 25 openings a page


def _taleo_body(query: str, page: int) -> dict[str, Any]:
    """The search the career section's own page sends: a keyword, no filters, newest first."""
    filters = ["POSTING_DATE", "LOCATION", "JOB_FIELD", "JOB_TYPE", "JOB_SCHEDULE", "JOB_LEVEL"]
    advanced = ["ORGANIZATION", "LOCATION", "JOB_FIELD", "JOB_NUMBER", "URGENT_JOB", "EMPLOYEE_STATUS", "STUDY_LEVEL",
                "WILL_TRAVEL", "JOB_SHIFT"]
    return {"multilineEnabled": False,
            "sortingSelection": {"sortBySelectionParam": "3", "ascendingSortingOrder": "false"},
            "fieldData": {"fields": {"KEYWORD": query, "LOCATION": ""}, "valid": True},
            "filterSelectionParam": {"searchFilterSelections": [{"id": f, "selectedValues": []} for f in filters]},
            "advancedSearchFiltersSelectionParam": {
                "searchFilterSelections": [{"id": f, "selectedValues": []} for f in advanced]},
            "pageNo": page}


async def _taleo(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Taleo career sections answer their own page's search with JSON, 25 openings a page.
    It needs the time zone headers the page sends (without them: HTTP 500)."""
    host, section, portal = cfg["host"], cfg.get("section", "ex"), cfg["portal"]
    api = f"https://{host}/careersection/rest/jobboard/searchjobs?" + urlencode({"lang": "en", "portal": portal})
    headers = {"Accept": "application/json", "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest",
               "tz": "GMT-07:00", "tzname": "America/Phoenix"}
    out: list[Listing] = []
    for page in range(1, TALEO_PAGES + 1):
        r = await _send(client, "POST", api, json=_taleo_body(query, page), headers=headers)
        _raise_for(r, api)
        data = _json(r, api)
        if data.get("careerSectionUnAvailable") and not data.get("requisitionList"):
            # (the board closed for now, Kforce's of Dec 19: the site's trouble, never "nothing found")
            raise SearchError(f"{host} says its job board is unavailable right now")
        rows = data.get("requisitionList") or []
        for req in rows:
            columns = [str(c) for c in req.get("column") or []]
            linked = req.get("linkedColumn")
            title = (columns[linked] if isinstance(linked, int) and 0 <= linked < len(columns) else
                     columns[0] if columns else "").strip()
            job = str(req.get("contestNo") or req.get("jobId") or "")
            if not title or not job:
                continue
            places = [p for i in req.get("locationsColumns") or [] if isinstance(i, int) and 0 <= i < len(columns)
                      for p in _taleo_places(columns[i])]
            when = next((d for d in map(posted_date, columns[1:]) if d), "")
            out.append(Listing(company="", title=title, ats="taleo", external_id=job,
                               url=f"https://{host}/careersection/{section}/jobdetail.ftl?" + urlencode({"job": job,
                                                                                                        "lang": "en"}),
                               location="; ".join(_taleo_place(x) for x in places), posted=when))
        size = int((data.get("pagingData") or {}).get("pageSize") or 25)
        if len(rows) < size or len(out) >= limit:  # (its total can be more than it lists: a short page ends it)
            break
    return out


def _taleo_places(column: str) -> list[str]:
    """A row's places: a JSON list in a string (Kforce's), or the place as it's written."""
    try:
        value = json.loads(column)
    except ValueError:
        value = column
    return [str(x).strip() for x in (value if isinstance(value, list) else [value]) if str(x).strip()]


def _taleo_place(place: str) -> str:
    """Taleo's "Arizona-Phoenix" (state, then town) as "Phoenix, Arizona"."""
    state, _, town = place.partition("-")
    return f"{town.strip()}, {state.strip()}" if town.strip() and state.strip() else place.strip()


# ----------------------------------------------------------------- Talemetry job sites (Valleywise Health)
TALEMETRY_PAGES = 4  # pages per wording; 25 openings a page
TALEMETRY_PAGE = 25
_TALEMETRY_FOUND = re.compile(r"\b\d[\d,]* .{0,200}?\bjobs? found\b", re.I)  # its heading: "0 zzqxjv jobs found"


async def _talemetry(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Symplr's Talemetry job sites (jobs.valleywisehealth.org) draw their search results on
    the server, 25 a page, each with its place."""
    base = str(cfg).rstrip("/")
    out: list[Listing] = []
    for page in range(1, TALEMETRY_PAGES + 1):
        url = f"{base}/jobs/search?" + urlencode({"q": query, "page": page})
        r = await _send(client, "GET", url)
        # (an AWS WAF challenge, Valleywise's since Nov 17: a bot check, never got around; what was read stays)
        if r.status_code == 202 or r.headers.get("x-amzn-waf-action"):
            checked = SearchError(f"{base} answered with a bot check; search it on its own page", status=403)
            if out:
                _turned_away(checked)
                break
            raise checked
        _raise_for(r, url)
        rows = parse_talemetry(r.text, base)
        if page == 1 and not rows and not _TALEMETRY_FOUND.search(
                " ".join(BeautifulSoup(r.text, "html.parser").get_text(" ").split())):
            raise SearchError(f"No job list from {url.split('?')[0]} (neither openings nor how many it found)")
        out.extend(rows)
        if len(rows) < TALEMETRY_PAGE or len(out) >= limit:
            break
    return out


def parse_talemetry(html: str, base: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    out: list[Listing] = []
    for item in soup.select("div.jobs-section__item"):
        link = item.select_one("h4 a[href]")
        if link is None or not link.get_text(strip=True):
            continue
        url = urljoin(base + "/", str(link["href"]))
        marker = item.select_one("i.fa-map-marker")
        cell = marker.find_parent(class_="jobcardtext") if marker is not None else None
        m = re.search(r"/jobs/(\d+)", url)
        out.append(Listing(company="", title=link.get_text(" ", strip=True), url=url, ats="talemetry",
                           location=cell.get_text(" ", strip=True) if cell is not None else "",
                           external_id=m.group(1) if m else ""))
    return out


# ----------------------------------------------------------------- Phoenix Children's own job site
async def _phoenixchildrens(client: httpx.AsyncClient, cfg: Any, query: str, limit: int,
                            terms: list[str]) -> list[Listing]:
    """Phoenix Children's own job site lists every opening on one page (about 300), each
    with its department, schedule and place ("Recruitment | Full-Time | Phoenix")."""
    base = str(cfg).rstrip("/")
    url = f"{base}/Positions/"
    page = await _board_page(client, url)
    return _titled(_whole_board(parse_phoenixchildrens(page, base), url, page, "div.positions, div.blog-items"), query)


def parse_phoenixchildrens(html: str, base: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    out: list[Listing] = []
    seen: set[str] = set()
    for item in soup.select("div.blog-item"):
        link = item.select_one('h2 a[href*="/Positions/Posting/"]')
        if link is None or not link.get_text(strip=True):
            continue
        url = urljoin(base + "/", str(link["href"]))
        if url in seen:
            continue
        seen.add(url)
        line = item.select_one("div.d-block")
        parts = [x.strip() for x in (line.get_text(" ", strip=True) if line is not None else "").split("|")]
        place = parts[-1] if len(parts) >= 3 else ""
        out.append(Listing(company="", title=link.get_text(" ", strip=True), url=url, ats="custom",
                           location=f"{place}, AZ" if place and not _REMOTEISH.search(place) else place,
                           external_id=url.rstrip("/").rsplit("/", 1)[-1],
                           employment_type=parts[1] if len(parts) >= 3 else ""))  # ("Full-Time", "PRN")
    return out


# ----------------------------------------------------------------- iCIMS Jibe job sites (PetSmart, Sprouts, State Farm)
JIBE_PAGES = 3  # pages per wording at most; 100 openings a page
JIBE_PAGE = 100
_ICIMS_APPLY = re.compile(r"^(https://[\w.-]+\.icims\.com)/jobs/(\d+)/login", re.I)


async def _jibe(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """iCIMS's Jibe job sites (jobs.sprouts.com, careers.petsmart.com) answer their own page's
    search with JSON, 100 openings a page, filtered to a state when the search is in one.
    Each opening links to its iCIMS posting, where the desk applies, when it has one."""
    host = urlsplit(str(cfg) if "//" in str(cfg) else f"https://{cfg}").hostname or str(cfg)
    state = icims_state(terms)
    # Not one state ("Phoenix | Remote", a town the plugin doesn't place): the national list is
    # read further, as its few local openings are anywhere in it (PetSmart's: 1900 of them)
    want = max(limit, AREA_SCAN) if terms and not state else limit
    out: list[Listing] = []
    for page in range(1, JIBE_PAGES + 1):
        params = {"keywords": query, "page": page, "limit": JIBE_PAGE,
                  **({"location": US_STATES[state]} if state else {})}
        url = f"https://{host}/api/jobs?" + urlencode(params)
        r = await _send(client, "GET", url, headers={"Accept": "application/json"})
        _raise_for(r, url)
        jobs = _json(r, url).get("jobs") or []
        for item in jobs:
            data = item.get("data") or {}
            title, slug = str(data.get("title") or "").strip(), str(data.get("slug") or data.get("req_id") or "")
            if not title or not slug:
                continue
            page_url = f"https://{host}/jobs/{quote(slug)}?lang=en-us"
            m = _ICIMS_APPLY.match(str(data.get("apply_url") or ""))
            where = data.get("full_location") or ", ".join(str(x) for x in (data.get("city"), data.get("state")) if x)
            out.append(Listing(company="", title=title, url=f"{m.group(1)}/jobs/{m.group(2)}/job" if m else page_url,
                               company_url=page_url if m else "", location=str(where or ""),
                               posted=str(data.get("posted_date") or "")[:10],
                               external_id=str(data.get("req_id") or slug), ats="icims" if m else "jibe"))
        if len(jobs) < JIBE_PAGE or len(out) >= want:
            break
    return out


# ----------------------------------------------------------------- Radancy TalentBrew career sites (Dignity Health)
TALENTBREW_PAGE = 100  # openings a page
TALENTBREW_PAGES = 5  # pages read, at most (the keyword search is loose: titles are matched afterwards)
_TB_ITEM = re.compile(r'<li class="list_item">(.*?)</li>', re.S)


def _tb_text(block: str, cls: str) -> str:
    m = re.search(rf'class="[^"]*\b{cls}\b[^"]*"[^>]*>(.*?)</', block, re.S)
    return html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""


async def _talentbrew(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Radancy TalentBrew career sites (Dignity Health's commonspirit.careers) answer their search
    page's own requests with the results as HTML, filtered to a state by the site's state filter
    (named in the first answer's filters). Each opening links to its own page, whose posting names
    the job system the desk applies on (iCIMS, for Dignity)."""
    host, org = str(cfg["host"]), str(cfg["org"])
    state = icims_state(terms)
    base: dict[str, Any] = {
        "ActiveFacetID": 0, "RecordsPerPage": TALENTBREW_PAGE, "Distance": 50, "RadiusUnitType": 0, "Keywords": query,
        "Location": "", "ShowRadius": "False", "IsPagination": "False", "SearchResultsModuleName": "Search Results",
        "SearchFiltersModuleName": "Search Filters", "SortCriteria": 0, "SortDirection": 0, "SearchType": 5,
        "OrganizationIds": org}

    async def page(n: int, facet: dict[str, Any]) -> dict[str, Any]:
        url = f"https://{host}/search-jobs/results?" + urlencode({**base, "CurrentPage": n, **facet})
        r = await _send(client, "GET", url,
                        headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"})
        _raise_for(r, url)
        return _json(r, url)

    data = await page(1, {})
    facet: dict[str, Any] = {}
    if state:
        name = US_STATES[state]
        m = re.search(rf'data-facet-type="3" data-id="([\d-]+)"[^>]*data-display="{re.escape(name)}, United States"',
                      str(data.get("filters") or ""))
        if m:
            facet = {"ActiveFacetID": m.group(1), "FacetFilters[0].ID": m.group(1), "FacetFilters[0].FacetType": 3,
                     "FacetFilters[0].Display": f"{name}, United States", "FacetFilters[0].IsApplied": "true",
                     "FacetFilters[0].FieldName": ""}
            data = await page(1, facet)
    out: list[Listing] = []
    for n in range(2, TALENTBREW_PAGES + 2):
        items = _TB_ITEM.findall(str(data.get("results") or ""))
        for block in items:
            link, title = re.search(r'href="(/job/[^"]+)"', block), _tb_text(block, "search-results-list__heading")
            if not link or not title:
                continue
            posted = _tb_text(block, "job-date-posted")
            if d := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", posted):
                posted = f"{d.group(3)}-{int(d.group(1)):02d}-{int(d.group(2)):02d}"
            out.append(Listing(company="", title=title, url=f"https://{host}{link.group(1)}",
                               location=_tb_text(block, "job-location"), posted=posted,
                               external_id=link.group(1).rsplit("/", 1)[-1],
                               ats="icims" if "icims.com" in _tb_text(block, "ats-url") else ""))
        if len(items) < TALENTBREW_PAGE or len(out) >= limit or n > TALENTBREW_PAGES:
            break
        data = await page(n, facet)
    return out


# ----------------------------------------------------------------- career-pages.com job sites (State of Arizona)
CAREERPAGES_PAGES = 3  # pages of 30 read for one wording, at most (one page each for several)
CAREERPAGES_WORDINGS = 4  # wordings searched, at most
CAREERPAGES_PAUSE = 1.5  # seconds between requests: its AWS WAF challenges a quick run of them
CAREERPAGES_COOLDOWN = 900  # seconds a site that challenged is left alone
_CHALLENGED: dict[str, float] = {}  # site -> when it last answered with a bot check
_CP_ROW = re.compile(r'<tr role="link"[^>]*data-job-url="([^"]+)"(.*?)</tr>', re.S)


def _cp_place(place: str, state: str) -> str:
    """A place as the site writes it ("PHOENIX", "REMOTE OPTIONS", "VARIOUS-STATEWIDE"), as a
    person would: "Phoenix, AZ", "Remote (Arizona)", "Statewide (Arizona)"."""
    upper = place.upper()
    region = US_STATES.get(state, state)
    if "REMOTE" in upper:  # ("REMOTE OPTIONS": an option, never sure: workplace.location_said)
        said = "Remote options" if "OPTION" in upper else "Remote"
        return f"{said} ({region})" if region else said
    if re.search(r"VARIOUS|STATEWIDE", upper):
        return f"Statewide ({region})" if region else "Statewide"
    name = " ".join("Mc" + w[2:].capitalize() if w.startswith("mc") and len(w) > 3 else w.capitalize()
                    for w in place.lower().split())
    return f"{name}, {state}" if state else name


async def _careerpages(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """career-pages.com job sites (the State of Arizona's azstatejobs.gov) list a search's openings
    as a table, 30 a page: title, places ("PHOENIX", "REMOTE OPTIONS") and closing date. The places
    carry no state; a site whose jobs are all in one (`state: AZ`) gets it added.

    Its AWS WAF challenges a quick run of requests, and bot checks are never got around: the
    requests are paced and never retried, a challenge ends the search (keeping what was read
    before it), and the site is left alone for a while after one. The person then searches the
    site's own page."""
    site = str(cfg["url"]).rstrip("/")
    state = str(cfg.get("state") or "")
    if time.monotonic() - _CHALLENGED.get(site, float("-inf")) < CAREERPAGES_COOLDOWN:
        raise SearchError(f"{site} answered with a bot check a few minutes ago; search it on its own page",
                          status=403)
    words = alternatives(query)[:CAREERPAGES_WORDINGS] or [query]
    pages = CAREERPAGES_PAGES if len(words) == 1 else 1
    out: list[Listing] = []
    asked = 0
    for wording in words:
        for n in range(1, pages + 1):
            if asked:
                await asyncio.sleep(CAREERPAGES_PAUSE)
            asked += 1
            url = f"{site}/jobs/search?" + urlencode({"page": n, "query": wording})
            r = await client.request("GET", url, headers={"Accept": "text/html"})  # once: no retries
            _heard()
            if r.status_code == 202 or r.headers.get("x-amzn-waf-action"):
                _CHALLENGED[site] = time.monotonic()
                checked = SearchError(f"{site} answered with a bot check; search it on its own page", status=403)
                if out:
                    _turned_away(checked)
                    return out
                raise checked
            _raise_for(r, url)
            rows = _CP_ROW.findall(r.text)
            for link, row in rows:
                title = re.search(r'aria-label="Title: ([^"]+)"', row)
                if not title:
                    continue
                places = dict.fromkeys(html.unescape(p).strip()
                                       for p in re.findall(r'aria-label="Location: ([^"]+)"', row))
                req = re.search(r'aria-label="Requisition Identifier: ([^"]+)"', row)
                out.append(Listing(company="", title=html.unescape(title.group(1)).strip(), url=html.unescape(link),
                                   location="; ".join(dict.fromkeys(_cp_place(p, state) for p in places)),
                                   external_id=req.group(1) if req else ""))
            if len(rows) < 30 or len(out) >= limit:
                break
        if len(out) >= limit:
            break
    return out


# ----------------------------------------------------------------- Jobvite job boards (Knight-Swift)
JOBVITE_CATEGORIES = 10  # categories read past their first 20 openings ("Show More"), per search


async def _jobvite(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Jobvite boards (jobs.jobvite.com/<company>/jobs) list their openings by category, the
    first 20 of each with its place; a longer category's "Show More" lists the rest on a
    search page of its own (Knight-Swift's Operations and Shop, Oct 2026)."""
    base = f"https://jobs.jobvite.com/{str(cfg).strip('/')}"
    board = BeautifulSoup(await _board_page(client, f"{base}/jobs"), "html.parser")  # (parsed once: a big page)
    found = parse_jobvite(board, base)
    more = dict.fromkeys(urljoin(base + "/", str(a["href"])) for a in board.select('a[href*="search?c="]'))
    for url in list(more)[:JOBVITE_CATEGORIES]:
        found += parse_jobvite(await _board_page(client, url), base)
    if not found and board.select_one(".jv-page-body") is None:  # (see _whole_board)
        raise SearchError(f"No job list from {base}/jobs (neither openings nor the board's own page)")
    return _titled(list({x.url: x for x in found}.values()), query)


def parse_jobvite(html: str | BeautifulSoup, base: str) -> list[Listing]:
    """A board's openings, as its category lists (div.jv-job-item) or a search page's table
    rows show them: each name's link and, beside it, its place."""
    soup = html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "html.parser")
    out: list[Listing] = []
    seen: set[str] = set()
    for name in soup.select(".jv-job-list-name"):
        link = name.select_one('a[href*="/job/"]')
        if link is None or not link.get_text(strip=True):
            continue
        url = urljoin(base + "/", str(link["href"]))
        if url in seen:
            continue
        seen.add(url)
        row = name.find_parent(class_="jv-job-item") or name.find_parent("tr") or name.parent
        where = row.select_one(".jv-job-list-location") if row is not None else None
        out.append(Listing(company="", title=link.get_text(" ", strip=True), url=url, ats="jobvite",
                           location=" ".join(where.get_text(" ", strip=True).split()) if where is not None else "",
                           external_id=url.rstrip("/").rsplit("/", 1)[-1]))
    return out


# ----------------------------------------------------------------- NEOGOV (governmentjobs.com: public agencies)
NEOGOV_LIST = "https://www.governmentjobs.com/careers/home/index"
NEOGOV_PAGES = 12  # pages read, at most; 10 openings a page (UMC's board: 72, Nov 2026)


async def _neogov(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """NEOGOV's agency boards (www.governmentjobs.com/careers/<agency>) answer their own page's list request with
    the board as HTML, 10 openings a page and how many there are in all; its keyword box doesn't narrow that answer,
    so the board is read whole (titles matched here). Each opening's row gives its type, pay, posting date and, on
    most boards, its place; a board that names none (Clark County's) gets its entry's `place`. The plain address
    (/careers/<agency>) answers only the page's frame, its list drawn by its script."""
    agency = str(cfg["agency"] if isinstance(cfg, dict) else cfg).strip("/")
    place = str(cfg.get("place") or "") if isinstance(cfg, dict) else ""
    base = f"https://www.governmentjobs.com/careers/{agency}"
    found: dict[str, Listing] = {}
    pages = 1
    n = 1
    while n <= min(pages, NEOGOV_PAGES):
        url = f"{NEOGOV_LIST}?" + urlencode({"agency": agency, "sort": "PositionTitle", "isDescendingSort": "false",
                                             "page": n})
        r = await _send(client, "GET", url, headers={"X-Requested-With": "XMLHttpRequest"})
        _raise_for(r, url)
        soup = BeautifulSoup(r.text, "html.parser")
        rows = parse_neogov(soup, place)
        if n == 1:
            count = soup.select_one("#job-postings-number")
            total = count.get_text(strip=True).replace(",", "") if count is not None else ""
            if not total.isdigit():  # (see _whole_board)
                raise SearchError(f"No job list from {base} (neither openings nor how many it has)")
            pages = math.ceil(int(total) / len(rows)) if rows else 1
        if not set(x.url for x in rows) - set(found):  # (a page past the last answers the first again)
            break
        found.update((x.url, x) for x in rows)
        n += 1
    return _titled(list(found.values()), query)


def _neogov_column(row: Any, name: str) -> str:
    cell = row.select_one(f"td.job-table-{name}")
    return " ".join(cell.get_text(" ", strip=True).split()) if cell is not None else ""


def parse_neogov(page: str | BeautifulSoup, place: str = "") -> list[Listing]:
    """A NEOGOV board page's openings, from its table view (a column a class: job-table-type, -salary, -posted,
    -location), or only their names from its list view's links when the table isn't there. Its pay column is the
    system's own pay field ("$39.26 - $58.04 Hourly", "See Position Description"). `place`: for an opening whose row
    names none."""
    soup = page if isinstance(page, BeautifulSoup) else BeautifulSoup(page, "html.parser")
    out: list[Listing] = []
    rows = [(th, th.find_parent("tr") or th) for th in soup.select("th.job-table-title[data-job-id]")]
    for cell, row in rows or [(li, li) for li in soup.select("li.list-item[data-job-id]")]:
        link = cell.select_one("a.item-details-link[href]")
        if link is None or not link.get_text(strip=True):
            continue
        out.append(Listing(company="", title=" ".join(link.get_text(" ", strip=True).split()),
                           url=urljoin("https://www.governmentjobs.com/", str(link["href"])), ats="neogov",
                           location=_neogov_column(row, "location") or place,
                           posted=posted_date(_neogov_column(row, "posted")), external_id=str(cell["data-job-id"]),
                           employment_type=_neogov_column(row, "type"),  # ("Full-Time", "PERMANENT", "PART-TIME")
                           **pay_fields(parse_pay(_neogov_column(row, "salary"), whole=True, source="structured"))))
    return out


# ----------------------------------------------------------------- Randstad's own jobs (randstadusa.com)
RANDSTAD_PAGES = 4  # pages read nationwide; 30 openings a page


async def _randstad(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Randstad's internal jobs (randstadusa.com/jobs/internal/) are listed in the page's own
    data (window.__ROUTE_DATA__), 30 a page: one state's on a page of its own
    (/jobs/internal/arizona/), the whole country's over several."""
    base = str(cfg).rstrip("/")
    state = icims_state(terms)
    urls = ([f"{base}/{US_STATES[state].lower().replace(' ', '-')}/"] if state else
            [f"{base}/"] + [f"{base}/page-{n}/" for n in range(2, RANDSTAD_PAGES + 1)])
    found: list[Listing] = []
    for n, url in enumerate(urls):
        try:
            batch = parse_randstad(await _board_page(client, url))
        except SearchError:
            if not n:
                raise
            break  # a later page that won't read ends the reading; what's found stands
        found += batch
        if not batch:
            break
    return _titled(list({x.url: x for x in found}.values()), query)


def parse_randstad(html: str) -> list[Listing]:
    """A page's openings, from its data's search results (none there is a page with none; no
    search results at all, a page the parser no longer reads)."""
    at = html.find("window.__ROUTE_DATA__")
    start = html.find("{", at) if at >= 0 else -1
    data: Any = None
    if start >= 0:
        try:
            data, _ = json.JSONDecoder().raw_decode(html, start)
        except ValueError:
            pass
    results = data.get("searchResults") if isinstance(data, dict) else None
    if not isinstance(results, dict):
        raise SearchError("No job list in Randstad's page (its window.__ROUTE_DATA__ has no searchResults)")
    out: list[Listing] = []
    for hit in results.get("hits") or []:
        title, url = str(hit.get("title") or "").strip(), str(hit.get("detailsUrl") or hit.get("applyUrl") or "")
        if not title or not url:
            continue
        where = hit.get("jobLocation") or {}
        out.append(Listing(company="", title=title, url=url.split("?")[0], ats="custom",
                           location=", ".join(str(x) for x in (where.get("city"), where.get("stateAbbreviation") or
                                                               where.get("state")) if x),
                           posted=posted_date(int(hit["createdDate"]) // 1000)
                           if str(hit.get("createdDate") or "").isdigit()
                           else "", external_id=str(hit.get("atsReference") or "")))
    return out


# ----------------------------------------------------------------- m-cloud (a Google Cloud Talent job search)
MCLOUD_API = "https://jobsapi-google.m-cloud.io/api/job/search"
MCLOUD_PAGE = 100  # openings a request answers


async def _mcloud(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Career sites whose search is a Google Cloud Talent search at jobsapi-google.m-cloud.io
    (Edward Jones'): the words go in, openings from anywhere come out, 100 a page. It takes no
    place, so a search in an area reads further, and keep_listings keeps the area's."""
    company = str(cfg["company"] if isinstance(cfg, dict) else cfg)  # a block without one fails loudly
    if terms:
        limit = max(limit, AREA_SCAN)
    out: dict[str, Listing] = {}
    offset = 0
    while len(out) < limit:
        r = await _send(client, "GET", MCLOUD_API, params={"companyName": company, "query": query,
                                                           "pageSize": MCLOUD_PAGE, "offset": offset})
        _raise_for(r, MCLOUD_API)
        data = _json(r, MCLOUD_API)
        hits = data.get("searchResults") or []
        for listing in parse_mcloud(data):  # an opening listed twice (two ids) counts once, by its number
            out.setdefault(listing.external_id or listing.url, listing)
        offset += len(hits)
        if not hits or offset >= int(data.get("totalHits") or 0):
            break
    return list(out.values())[:limit]


def parse_mcloud(data: dict[str, Any]) -> list[Listing]:
    """Its openings, without the copies for the employer's own staff ("is_internal": "Internal"):
    Edward Jones' Apply on those goes to its staff site, and the public site says a staff-only
    one has expired (Oct 2026). An opening open to the public has a copy of its own."""
    found: list[Listing] = []
    for hit in data.get("searchResults") or []:
        job = hit.get("job") or {}
        title, url = str(job.get("title") or "").strip(), str(job.get("url") or "")
        if not title or not url or re.match(r"\s*(?:internal|true)\b", str(job.get("is_internal")), re.I):
            continue
        places = [", ".join(str(x) for x in (job.get("primary_city"), job.get("primary_state")) if x)]
        places += [", ".join(str(x) for x in (p.get("addtnl_city"), p.get("addtnl_state")) if x)
                   for p in job.get("addtnl_locations") or [] if isinstance(p, dict)]
        found.append(Listing(company="", title=title, url=url, ats="custom",
                             location="; ".join(dict.fromkeys(p for p in places if p)),
                             posted=str(job.get("open_date") or "")[:10], external_id=str(job.get("ref") or "")))
    return found


# ----------------------------------------------------------------- KPMG's own job search (kpmguscareers.com)
# What its search page calls: the theme's address (the page's hidden #template-url) and
# page-templates/google/get-jobs.php, as the theme's script builds it (live, Oct 2026)
KPMG_API = "https://www.kpmguscareers.com/wp-content/themes/understrap-child-main/page-templates/google/get-jobs.php"
KPMG_PAGES = 20  # pages read, at most; 12 openings a page (Phoenix's and Tempe's: 135, Oct 2026)


async def _kpmg(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """KPMG's careers site (WordPress over a Google Cloud Talent search) answers its search page's
    own call with JSON holding the openings as HTML, 12 a page. Its place filter takes the site's
    own place names (`kpmg: ["Phoenix, AZ", "Tempe, AZ"]`), but not with words: a keyword search
    ignores it (Montvale and McLean analysts for Phoenix, Oct 2026). So the places' openings are
    read whole and their titles matched here. An opening in more than about 50 places comes as
    several, each with some of them, under one job number."""
    places = [cfg] if isinstance(cfg, str) else list(cfg)
    # "Phoenix, AZ|Tempe, AZ|", as the page sends it
    params = {"ajax": 1, "location-filter": "".join(f"{p}|" for p in places)}
    found: dict[str, Listing] = {}
    read = 0
    for page in range(1, KPMG_PAGES + 1):
        r = await _send(client, "GET", KPMG_API, params={**params, "spage": page})
        _raise_for(r, KPMG_API)
        try:
            postings = r.json()["postings"]
            jobs, total = str(postings["jobs"]), int(postings["size"])
        except (ValueError, KeyError, TypeError) as e:
            raise SearchError(f"No job list from {KPMG_API}") from e
        listings = parse_kpmg(jobs)
        if not listings and not found and total:
            raise SearchError(f"No job list from {KPMG_API} (it counts {total} openings, none of them readable)")
        for listing in listings:
            first = found.setdefault(listing.external_id, listing)
            if first is not listing:
                first.location = _merge_places([*first.location.split("; "), *listing.location.split("; ")])
        read += len(listings)
        if not listings or read >= total:
            break
    return _titled(list(found.values()), query)


def parse_kpmg(page: str) -> list[Listing]:
    """A page's openings: each one's link (/jobdetail/?jobId=…), and in its list view its title
    and its practice and places ("Advisory | Phoenix, AZ; Tempe, AZ"); the grid view says only
    "29 Locations". Apply goes to KPMG's Avature portal."""
    out: list[Listing] = []
    for item in BeautifulSoup(page, "html.parser").select("div.search--item"):
        link, title = item.select_one('a[href*="jobId="]'), item.select_one(".list-view .h5")
        m = re.search(r"jobId=(\d+)", str(link["href"])) if link is not None else None
        if m is None or title is None or not title.get_text(strip=True):
            continue
        line = item.select_one(".list-view .text-xs")
        where = re.split(r"\s*\|\s*", " ".join(line.get_text(" ", strip=True).split()))[-1] if line is not None else ""
        out.append(Listing(company="", title=title.get_text(" ", strip=True), location=where, ats="avature",
                           url=f"https://www.kpmguscareers.com/jobdetail/?jobId={m.group(1)}", external_id=m.group(1)))
    return out


# ----------------------------------------------------------------- Avature career portals (Deloitte)
AVATURE_PAGE = 10  # openings a results page shows, whatever it asks for (Deloitte's, Oct 2026)
AVATURE_PAGES = 6  # pages read for one wording, at most; half that each for several (a page takes 1-2 s)
AVATURE_PLACE_PAGES = 20  # postings in several places read for theirs, per search
_SEVERAL_PLACES = re.compile(r"multiple locations", re.I)  # how a portal lists a posting in several places


async def _avature(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Avature career portals (Deloitte's apply.deloitte.com) draw a search's openings on the
    server, 10 a page: each one's title, link (/JobDetail/<title>/<number>) and place, or
    "Multiple Locations" for one offered in several (most of Deloitte's). The portal's State
    filter, a field of its own (`state_field: 9336`), takes the portal's own number for a state
    (`states: {AZ: 690346}`) and words with it: a search in a state it names is filtered to it,
    one elsewhere or anywhere is searched nationwide. The search takes the whole query, its
    wordings at once: an opening several of them find is one, and its places are read once."""
    url = str(cfg["url"]).rstrip("/") + "/"
    state = icims_state(terms)
    states = {str(k).upper(): v for k, v in (cfg.get("states") or {}).items()}
    where = {f"{cfg['state_field']}[]": states[state]} if state in states else {}
    words = alternatives(query)

    async def search(wording: str) -> list[Listing]:
        rows: list[Listing] = []
        for n in range(AVATURE_PAGES if len(words) == 1 else AVATURE_PAGES // 2):
            # sorted: without it, the portal answers with a redirect to the same search sorted (a second more)
            params = {"search": wording, "listFilterMode": 1, "sort": "relevancy", "jobRecordsPerPage": AVATURE_PAGE,
                      "jobOffset": n * AVATURE_PAGE, **where}
            r = await _send(client, "GET", url, params=params)
            _raise_for(r, url)
            page = parse_avature(r.text, str(r.url))
            rows += page
            if len(page) < AVATURE_PAGE or len(rows) >= limit:
                break
        return rows

    found: dict[str, Listing] = {}
    failed: list[BaseException] = []
    for rows in await asyncio.gather(*(search(w) for w in words), return_exceptions=True):
        if isinstance(rows, BaseException):
            failed.append(rows)
            continue
        for listing in rows:
            found.setdefault(listing.url, listing)
    if failed and not found:  # (one wording's failure still leaves the others' openings)
        raise failed[0]
    out = list(found.values())
    if where:
        await _avature_places(client, out, query, terms)
    return out


def parse_avature(page: str, base: str) -> list[Listing]:
    """A results page's openings, each with the last part of the line under its title as its
    place (Deloitte's "Deloitte US | Deloitte Tax LLP | Tempe, Arizona, United States"). A page
    that is neither results nor "No jobs found" isn't the portal's search."""
    soup = BeautifulSoup(page, "html.parser")
    items = soup.select("article.article--result")
    if not items and soup.select_one(".article--result--nojobs") is None:
        raise SearchError(f"No job list from {base.split('?')[0]}")
    out: list[Listing] = []
    for item in items:
        link = item.select_one('a[href*="/JobDetail/"]')
        m = re.search(r"/JobDetail/(?:[^/?#]+/)?(\d+)/?(?:[?#]|$)", str(link["href"])) if link is not None else None
        if m is None or link is None or not link.get_text(strip=True):
            continue
        parts = item.select(".article__header__text__subtitle span")
        out.append(Listing(company="", title=link.get_text(" ", strip=True), url=urljoin(base, str(link["href"])),
                           location=" ".join(parts[-1].get_text(" ", strip=True).split()) if parts else "",
                           external_id=m.group(1), ats="avature"))
    return out


def avature_places(page: str) -> list[str]:
    """The places a posting's own page lists under "Same job available in 52 locations"."""
    found = (p.get_text(" ", strip=True)
             for p in BeautifulSoup(page, "html.parser").select(".article__header--locations p"))
    return list(dict.fromkeys(" ".join(p.split()) for p in found if p))


async def _avature_places(client: httpx.AsyncClient, listings: list[Listing], query: str, terms: list[str]) -> None:
    """The State filter isn't the last word on a posting in several places: about one in six of
    Deloitte's Arizona ones list no Arizona place on their own pages (25 of 150 opened, live,
    Oct 2026). So those are read for their places, the ones whose titles match first, and say
    the area's and how many more ("Tempe, Arizona, United States (+51 more)"), or all of theirs
    when none is in it (keep_listings then leaves them out). The rest stay "check the posting"."""
    sem = asyncio.Semaphore(4)

    async def one(listing: Listing) -> None:
        async with sem:
            try:
                r = await _send(client, "GET", listing.url)
                _raise_for(r, listing.url)
            except Exception:  # an unreadable posting keeps what the list said
                return
        places = avature_places(r.text)
        here = [p for p in places if location_matches(p, terms) is True]
        more = len(places) - len(here)
        if here:
            listing.location = "; ".join(here) + (f" (+{more} more)" if more else "")
        elif places:
            listing.location = "; ".join(places)

    several = sorted((x for x in listings if _SEVERAL_PLACES.fullmatch(x.location.strip())),
                     key=lambda x: not title_matches(x.title, query))
    await asyncio.gather(*(one(x) for x in several[:AVATURE_PLACE_PAGES]))


# ----------------------------------------------------------------- Cornerstone OnDemand career sites (Linde, Matheson)
CSOD_PAGE = 100  # openings a request asks for (the site's own page asks for 25; 100 are answered, Oct 2026)
CSOD_PAGES = 5  # pages read per wording, at most
CSOD_SEARCH = "rec-job-search/external/jobs"  # on the site's region's API host (its page's endpoints.cloud)


async def _csod(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Cornerstone OnDemand career sites (linde.csod.com/ux/ats/careersite/23/home?c=linde). The
    site's page carries an anonymous token and its region's API address (csod.context), where its
    search posts the words and gets openings back as JSON, each with its places. A search in one
    state uses the site's own State filter, whose values are the state's code ("az" on Linde's and
    Matheson's, live, Oct 2026); elsewhere the openings from anywhere are read further, and
    keep_listings keeps the area's."""
    site = str(cfg)
    parts = csod_parts(site)
    if not parts:
        raise SearchError(f"Not a Cornerstone career site address: {cfg}")
    r = await _send(client, "GET", site)
    _raise_for(r, site)
    ctx = csod_context(r.text)
    token, cloud = ctx.get("token"), str((ctx.get("endpoints") or {}).get("cloud") or "")
    # the token goes only to Cornerstone's own API hosts (us.api.csod.com, eu-fra.api.csod.com)
    if not token or not cloud.startswith("https://") or shared_system(cloud) != "csod":
        raise SearchError(f"No Cornerstone search token and API address on {site.split('?')[0]}")
    api = urljoin(cloud, CSOD_SEARCH)
    state = icims_state(terms)
    want = max(limit, AREA_SCAN) if terms and not state else limit
    size = min(CSOD_PAGE, want)
    culture = str(ctx.get("cultureName") or "en-US")
    out: list[Listing] = []
    for page in range(1, CSOD_PAGES + 1):
        body = {"careerSiteId": int(parts["site"]), "careerSitePageId": int(parts["site"]), "pageNumber": page,
                "pageSize": size, "cultureId": ctx.get("cultureID") or 1, "searchText": query,
                "cultureName": culture, "states": [state.lower()] if state else [],
                "countryCodes": [], "cities": [], "placeID": "", "radius": None, "postingsWithinDays": None,
                "customFieldCheckboxKeys": [], "customFieldDropdowns": [], "customFieldRadios": []}
        r = await _send(client, "POST", api, json=body,
                        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        _raise_for(r, api)
        try:
            data = r.json()["data"]
            reqs, total = list(data["requisitions"] or []), int(data["totalCount"] or 0)
        except (ValueError, KeyError, TypeError) as e:
            raise SearchError(f"No job list from {api}") from e
        out += parse_csod(reqs, parts, us_dates=culture.lower() == "en-us")
        # (not a short page: a site answering fewer than asked still has its total to read)
        if not reqs or page * size >= total or len(out) >= want:
            break
    return out[:want]


def parse_csod(reqs: list[Any], parts: dict[str, str], us_dates: bool = True) -> list[Listing]:
    """A search's openings, each with its posting's page on the career site, which answers plain
    requests with its title (og:title). Dates are written the site's culture's way: M/D/YYYY read
    only for en-US ("9/10/2026" is 9 October on an en-GB site)."""
    out: list[Listing] = []
    for req in reqs:
        if not isinstance(req, dict):
            continue
        title, rid = str(req.get("displayJobTitle") or "").strip(), str(req.get("requisitionId") or "")
        if not title or not rid:
            continue
        places = [csod_place(p) for p in req.get("locations") or []]
        out.append(Listing(
            company="", title=title, ats="csod", external_id=rid,
            posted=posted_date(req.get("postingEffectiveDate")) if us_dates else "",
            url=f"https://{parts['host']}/ux/ats/careersite/{parts['site']}/home/requisition/{rid}?"
                + urlencode({"c": parts["corp"]}),
            location="; ".join(dict.fromkeys(p for p in places if p))))
    return out


# ----------------------------------------------------------------- Phenom career sites (EMD Electronics)
PHENOM_PAGE = 100  # openings a request asks for (it answers 100)
PHENOM_PAGES = 4  # pages read per wording, at most
PHENOM_PAGES_BY_PLACE = 8  # ... for an hourly employer asked once, by place (_ONCE)


async def _phenom(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Phenom career sites (careers.emdgroup.com) search with the page's own call: POST /widgets
    with "ddoKey": "refineSearch", which answers plain requests with the openings as JSON (live,
    Oct 2026). Given one state, the site's own state filter narrows them, by the state's name
    ("Arizona"); its openings' pages are /<country>/<language>/job/<id>."""
    conf = cfg if isinstance(cfg, dict) else {"host": cfg}
    host = re.sub(r"^https?://", "", str(conf["host"])).strip("/")  # a block without one fails loudly
    country, lang = str(conf.get("country") or "us"), str(conf.get("lang") or "en_us")
    api = f"https://{host}/widgets"
    state = _sf_state(terms)
    want = max(limit, AREA_SCAN) if terms and not state else limit
    size = min(PHENOM_PAGE, want)
    out: list[Listing] = []
    so_far = _SO_FAR.get()
    received = 0  # (the next page starts after what was given: a site may give fewer than asked)
    for _ in range(PHENOM_PAGES_BY_PLACE if _ONCE.get() else PHENOM_PAGES):
        body = {"lang": lang, "deviceType": "desktop", "country": country, "pageName": "search-results",
                "ddoKey": "refineSearch", "from": received, "size": size, "jobs": True, "counts": True,
                "all_fields": ["state"], "keywords": query, "global": True,
                "selected_fields": {"state": [state]} if state else {}}
        r = await _send(client, "POST", api, json=body, headers={"Accept": "application/json"})
        _raise_for(r, api)
        try:
            found = r.json()["refineSearch"]
            jobs, total = list((found.get("data") or {}).get("jobs") or []), int(found.get("totalHits") or 0)
            refused = int(found.get("status") or 200) >= 400  # an error said inside a 200 answer
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise SearchError(f"No job list from {api}") from e
        if refused:
            raise SearchError(f"No job list from {api} (status {found.get('status')})")
        if state:
            _counted(total)
        read = parse_phenom(jobs, f"https://{host}/{country}/{lang.split('_')[0]}")
        out += read
        if so_far is not None:
            so_far.extend(read)
        received += len(jobs)
        if not jobs or received >= total or len(out) >= want:
            break
    return out[:want]


def parse_phenom(jobs: list[Any], base: str) -> list[Listing]:
    """A Phenom search's openings, each at <base>/job/<id>, with all its places."""
    out: list[Listing] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title, jid = str(job.get("title") or "").strip(), str(job.get("jobId") or "").strip()
        if not title or not jid:
            continue
        listed = job.get("multi_location")
        places = [str(p).strip() for p in (listed if isinstance(listed, list) else [listed]) if p and str(p).strip()]
        out.append(Listing(company="", title=title, url=f"{base}/job/{quote(jid)}", ats="phenom",
                           location="; ".join(dict.fromkeys(places)) or str(job.get("location") or "").strip(),
                           posted=str(job.get("postedDate") or "")[:10], external_id=str(job.get("reqId") or jid)))
    return out


# ----------------------------------------------------------------- amazon.jobs
AMAZON_PAGE = 100  # openings a search reads: its first page, nearest the place first


async def _amazon(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """amazon.jobs answers its search page's own JSON search around a place: the employer
    list's address, latitude, longitude and radius (`loc_query`, `latitude`, `longitude`,
    `radius`). A search for anywhere searches the world. Each opening names every place it's
    offered in (a Seattle job is often in Tempe too)."""
    where = ({k: cfg[k] for k in ("loc_query", "latitude", "longitude", "radius") if cfg.get(k) is not None}
             if terms else {})
    params = {"base_query": query, "result_limit": AMAZON_PAGE, "offset": 0, "sort": "relevant", **where}
    url = "https://www.amazon.jobs/en/search.json?" + urlencode(params)
    r = await _send(client, "GET", url, headers={"Accept": "application/json"})
    _raise_for(r, url)
    out: list[Listing] = []
    for job in _json(r, url).get("jobs") or []:
        title, path = str(job.get("title") or "").strip(), str(job.get("job_path") or "")
        if not title or not path:
            continue
        places = _amazon_places(job.get("locations") or [])
        out.append(Listing(company="", title=title, url=urljoin("https://www.amazon.jobs/", path), ats="amazon",
                           location="; ".join(places)
                           or str(job.get("normalized_location") or job.get("location") or ""),
                           posted=posted_date(" ".join(str(job.get("posted_date") or "").split())),  # "July  9, 2026"
                           external_id=str(job.get("id_icims") or job.get("id") or "")))
    return out


def _amazon_places(locations: list[Any]) -> list[str]:
    """An opening's places, each a JSON object in a string: "Tempe, Arizona"."""
    places: list[str] = []
    for item in locations:
        try:
            place = json.loads(item) if isinstance(item, str) else item
        except ValueError:
            continue
        if isinstance(place, dict):
            town, state = str(place.get("city") or "").strip(), str(place.get("normalizedStateName") or "").strip()
            town = town.title() if town.isupper() else town  # "MESA" and "Mesa" are one place
            text = ", ".join(x for x in (town, state) if x) or str(place.get("normalizedCountryName") or "")
            if text and text.lower() not in (x.lower() for x in places):
                places.append(text)
    return places


# ----------------------------------------------------------------- Paycom (Ebara), through the browser
PAYCOM_TAKE = 100  # the page asks for 10 at a time
PAYCOM_PAGES = 3


def paycom_page_url(cfg: Any) -> str:
    return f"https://www.paycomonline.net/v4/ats/web.php/portal/{cfg}/career-page"


def paycom_rewrite(body: Any, skip: int = 0) -> Any:
    """Ask for PAYCOM_TAKE openings from `skip` instead of the page's first 10."""
    if not isinstance(body, dict) or "take" not in body:
        return None
    return {**body, "skip": skip, "take": PAYCOM_TAKE}


async def paycom_search(capture: Callable[..., Awaitable[Any]], cfg: Any, query: str,
                        found: list[Listing]) -> None:
    """Paycom career pages (Ebara) load their openings from Paycom's API under a session the
    page sets up, so the board is read in the browser, PAYCOM_TAKE openings per call, and
    titles are matched here. `capture` is BrowserSession.capture_json."""
    for page in range(PAYCOM_PAGES):
        skip = page * PAYCOM_TAKE
        data = await capture(paycom_page_url(cfg), "/job-posting-previews/search",
                             rewrite=lambda body, skip=skip: paycom_rewrite(body, skip))
        batch = parse_paycom(data, cfg)
        found.extend(listing for listing in batch if title_matches(listing.title, query))
        total = data.get("jobPostingPreviewsCount") if isinstance(data, dict) else None
        if skip + PAYCOM_TAKE >= total if isinstance(total, int) else len(batch) < PAYCOM_TAKE:
            return


def _paycom_place(text: str) -> str:
    """'Sacramento, CA - Sacramento, CA 95838' (the site, then its address) -> 'Sacramento, CA 95838'."""
    site, sep, address = text.partition(" - ")
    return address if sep and address.startswith(site) else text


def parse_paycom(data: Any, cfg: Any) -> list[Listing]:
    previews = data.get("jobPostingPreviews") or [] if isinstance(data, dict) else []
    out = []
    for p in previews:
        if not isinstance(p, dict) or not p.get("jobId"):
            continue
        title = re.sub(r"\s+", " ", str(p.get("jobTitle") or "")).strip()
        req = re.search(r"\s*\((\d+)\)$", title)  # "Field Service Technician II (33195)": Ebara's requisition number
        if req:
            title = title[:req.start()]
        listing = Listing(
            company="", title=title, url=f"https://www.paycomonline.net/v4/ats/web.php/portal/{cfg}/jobs/{p['jobId']}",
            location=_paycom_place(re.sub(r"\s+", " ", str(p.get("locations") or "")).strip()),
            posted=posted_date(p.get("postedOn")), external_id=req.group(1) if req else str(p["jobId"]), ats="paycom",
            **said_workplace(p.get("remoteType")),  # ("Hybrid", "Remote", "On-site"; "" for none)
            employment_type=str(p.get("positionType") or ""),  # ("Full Time")
        )
        if p.get("remoteType") and not listing.workplace:  # (a value it can't read: kept as Paycom said it)
            listing.notes.append(f"Paycom lists it as {p['remoteType']}")
        out.append(listing)
    return out


# ------------------------------------------------------- UKG Pro / UltiPro (Nikon), through the browser
UKG_TOP = 200  # the page asks for 50 at a time
UKG_PAGES = 3


def ukg_board_url(cfg: Any) -> str:
    """'https://recruiting2.ultipro.com/<TENANT>/JobBoard/<board id>/' (the board's own page)."""
    return str(cfg).split("?")[0].rstrip("/") + "/"


def ukg_rewrite(body: Any, skip: int = 0) -> Any:
    """Ask for UKG_TOP openings from `skip` instead of the page's first 50."""
    search = body.get("opportunitySearch") if isinstance(body, dict) else None
    if not isinstance(search, dict) or "Top" not in search:
        return None
    return {**body, "opportunitySearch": {**search, "Top": UKG_TOP, "Skip": skip}}


async def ukg_search(capture: Callable[..., Awaitable[Any]], cfg: Any, query: str, found: list[Listing]) -> None:
    """UKG Pro job boards (Nikon Precision) load their openings from the board's own API
    under the session its page sets up, so the board is read in the browser, UKG_TOP
    openings per call, and titles are matched here. `capture` is BrowserSession.capture_json."""
    board = ukg_board_url(cfg)
    for page in range(UKG_PAGES):
        skip = page * UKG_TOP
        data = await capture(board + "?q=&o=postedDateDesc", "/JobBoardView/LoadSearchResults",
                             rewrite=lambda body, skip=skip: ukg_rewrite(body, skip))
        batch = parse_ukg(data, board)
        found.extend(listing for listing in batch if title_matches(listing.title, query))
        total = data.get("totalCount") if isinstance(data, dict) else None
        if skip + UKG_TOP >= total if isinstance(total, int) else len(batch) < UKG_TOP:
            return


def _ukg_place(loc: Any) -> str:
    """'Chandler, AZ' from the address, else the board's own words for it ('Phoenix, AZ')."""
    if not isinstance(loc, dict):
        return ""
    address = loc.get("Address") or {}
    state = (address.get("State") or {}).get("Code") or (address.get("State") or {}).get("Name") or ""
    if address.get("City"):
        return ", ".join(x for x in (address["City"], state) if x)
    return loc.get("LocalizedDescription") or loc.get("LocalizedName") or state


def parse_ukg(data: Any, board: str) -> list[Listing]:
    opportunities = data.get("opportunities") or [] if isinstance(data, dict) else []
    out = []
    for o in opportunities:
        if not isinstance(o, dict) or not o.get("Id") or not o.get("Title"):
            continue
        places = list(dict.fromkeys(p for p in (_ukg_place(loc) for loc in o.get("Locations") or []) if p))
        out.append(Listing(
            company="", title=str(o["Title"]).strip(), url=f"{board}OpportunityDetail?opportunityId={o['Id']}",
            location="; ".join(places), posted=str(o.get("PostedDate") or "")[:10],
            external_id=str(o.get("RequisitionNumber") or o["Id"]), ats="ukg",
        ))
    return out


# ---------------------------------- SuccessFactors' newer job search (Edwards), through the browser
RMK_PAGE = 10  # the API answers 10 at a time
RMK_PAGES = 5
_STATE_SUFFIX = re.compile(r"(?:\s[-–]\s|\s\(|,\s)([A-Z]{2})\)?\s*$")  # "Onsite Service Engineer - AZ"


def rmk_wants(body: Any) -> bool:
    """The page's search call, not its facet-only first one."""
    return isinstance(body, dict) and "pageNumber" in body and not body.get("facetingOnly")


def rmk_rewrite(body: Any, query: str, page: int) -> Any:
    if not rmk_wants(body):
        return None
    return {**body, "keywords": query, "pageNumber": page}


async def rmk_search(capture: Callable[..., Awaitable[Any]], cfg: Any, query: str, found: list[Listing],
                     read: Callable[[str], Awaitable[str]] | None = None) -> None:
    """SuccessFactors' newer career sites (Edwards on jobs.atlascopcogroup.com) search through
    /services/recruiting/v1/jobs, which answers only the page's own session, so the search page
    (filtered to the employer and country by its address) is read in the browser, its own search
    call given the wording and a page number. The answer carries no locations, and the site's
    own location search finds nothing (Oct 2026): some titles end with the state ("Onsite
    Service Engineer - AZ"); the rest are read off each posting."""
    url = str(cfg["url"] if isinstance(cfg, dict) else cfg).strip()
    if not re.match(r"https?://", url, re.I):  # a person's own list may leave it off, as SuccessFactors' may
        url = "https://" + url.lstrip("/")
    site = re.match(r"https?://[^/]+", url, re.I)
    if site is None:
        raise ValueError(f"rmk: {url!r} isn't a search page's address")
    origin = site.group(0)
    mine: list[Listing] = []
    for page in range(RMK_PAGES):
        data = await capture(url, "/services/recruiting/v1/jobs", want=rmk_wants,
                             rewrite=lambda body, page=page: rmk_rewrite(body, query, page))
        batch = parse_rmk(data, origin)
        mine.extend(batch)
        total = data.get("totalJobs") if isinstance(data, dict) else None
        if (page + 1) * RMK_PAGE >= total if isinstance(total, int) else len(batch) < RMK_PAGE:
            break
    earlier: dict[str, Listing] = {}  # the listings an earlier wording of this search made, by address
    for x in found:
        if x.url not in earlier or (x.location and not earlier[x.url].location):
            earlier[x.url] = x
    for listing in mine:  # (what an earlier wording's read showed: its place and where it's done)
        before = earlier.get(listing.url)
        if before is None:
            continue
        listing.location = listing.location or before.location
        if not listing.workplace and before.workplace:
            listing.workplace, listing.workplace_source = before.workplace, before.workplace_source
    await rmk_places(mine, read)
    found.extend(mine)


async def _within(coro: Awaitable[None], seconds: float) -> bool:
    """Run `coro` for `seconds` at most: True when it finished, False when it was stopped.
    (asyncio.wait, not wait_for, whose Python 3.10 drops a cancellation of its caller.)"""
    waited = [0.0, -1.0, 0.0]  # (the seconds waited, since when it waits now (-1: it doesn't), its requests waiting)

    def stood() -> float:
        return waited[0] + (max(0.0, _now() - waited[1]) if waited[1] >= 0 else 0.0)

    token = _WAITED.set(waited)  # (the task below copies it: its waits on a Workday data centre are counted here)
    try:
        task = asyncio.ensure_future(coro)
    finally:
        _WAITED.reset(token)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
        allowed = 0.0
        # (the time it waited for a data centre's rest or turn is given back, as much again as its own time at most)
        while not done and (more := min(stood(), seconds) - allowed) > 0.01:
            allowed += more
            done, _ = await asyncio.wait({task}, timeout=more)
    except BaseException:  # (the search itself stopped: its requests end before the client closes too)
        task.cancel()
        await asyncio.wait({task}, timeout=5)
        raise
    if done:
        task.result()
        return True
    while not task.done():  # its requests end before the client they use closes
        task.cancel()
        await asyncio.wait({task}, timeout=1)
    return False


RMK_PLACE_PAGES = 30  # postings read for their place, per search
_RMK_TRIED = "rmk:"  # in _PLACES_READ, before a posting's address: its page was requested (whatever it showed)


def _plain_client() -> httpx.AsyncClient:
    """The HTTP client the searches read with."""
    return httpx.AsyncClient(headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
                             follow_redirects=True, timeout=httpx.Timeout(REQUEST_WAIT, connect=CONNECT_WAIT))


async def read_page(url: str, client: httpx.AsyncClient | None = None) -> str:
    """A page over plain HTTP, as the searches read them (on `client`, else on a client of its own)."""
    if client is None:
        async with _plain_client() as own:
            return await read_page(url, own)
    r = await _send(client, "GET", url)
    _raise_for(r, url)
    return r.text


@contextlib.asynccontextmanager
async def _reader(read: Callable[[str], Awaitable[str]] | None) -> AsyncIterator[Callable[[str], Awaitable[str]]]:
    """`read`, or read_page on one client for all the postings a search reads (not one each)."""
    if read is not None:
        yield read
        return
    async with _plain_client() as client:
        yield lambda url: read_page(url, client)


@contextlib.contextmanager
def places_read_once() -> Iterator[None]:
    """While this is open, the postings read for their place are remembered (_PLACES_READ), so each is requested
    once whatever the wording that finds it again. search_companies opens its own; the search tool opens this
    around the wordings it runs in the browser for one employer, which search_companies hands back unrun."""
    token = _PLACES_READ.set({})
    try:
        yield
    finally:
        _PLACES_READ.reset(token)


async def rmk_places(listings: list[Listing], read: Callable[[str], Awaitable[str]] | None = None) -> None:
    """Fill in the place of each listing that has none from its posting, whose header names
    the city and state ("Field Service Engineer · Service · Phoenix AZ · United States").
    Within one employer's search (places_read_once) a posting is requested once, whatever the
    wording that finds it again: one that showed no place, or couldn't be read, isn't tried again
    (live, Dec 2026: 83 requests for one employer's few postings). One past the cap, never tried,
    still is."""
    sem = asyncio.Semaphore(4)
    tried = _PLACES_READ.get()  # tried for an earlier wording of this search, if any (else: not known)
    todo = [x for x in listings if not x.location and (tried is None or _RMK_TRIED + x.url not in tried)]
    todo = todo[:RMK_PLACE_PAGES]
    if not todo:
        return
    if tried is not None:
        for x in todo:
            tried[_RMK_TRIED + x.url] = []

    async def one(listing: Listing, read: Callable[[str], Awaitable[str]]) -> None:
        async with sem:
            try:
                page = await read(listing.url)
            except Exception:  # an unreadable posting stays "check the posting"
                return
        soup = BeautifulSoup(page, "html.parser")
        listing.location = successfactors_place(soup) or listing.location
        if not listing.workplace:  # (its "On-Site" line, under the same title)
            for k, v in said_workplace(successfactors_workplace(soup)).items():
                setattr(listing, k, v)

    async with _reader(read) as reading:
        await asyncio.gather(*(one(x, reading) for x in todo))


def parse_rmk(data: Any, origin: str) -> list[Listing]:
    results = data.get("jobSearchResult") or [] if isinstance(data, dict) else []
    out = []
    for item in results:
        job = item.get("response") if isinstance(item, dict) else None
        if not isinstance(job, dict) or not job.get("id"):
            continue
        title = html.unescape(str(job.get("unifiedStandardTitle") or job.get("title") or "")).strip()
        slug = job.get("unifiedUrlTitle") or job.get("urlTitle") or re.sub(r"\W+", "-", title)
        locale = (job.get("supportedLocales") or ["en_US"])[0]
        state = _STATE_SUFFIX.search(title)
        out.append(Listing(
            company="", title=title, url=f"{origin}/job/{slug}/{job['id']}-{locale}",
            location=state.group(1) if state and state.group(1) in US_STATES else "",
            posted=posted_date(job.get("unifiedStandardStart")), external_id=str(job["id"]), ats="successfactors",
        ))
    return out


# ------------------------------------------------- SuccessFactors career sites' search pages (Qorvo, SRP)
SF_PAGES = 4  # pages per wording; a page holds 25 rows (Qorvo's table) or up to 100 tiles (SRP's)
_SF_MORE = re.compile(r"\+\s*(\d+)\s*more\W*$", re.I)  # "Greensboro, NC, US, 27409 +3 more…"
_SF_MORE_SHOWN = re.compile(r"\(\+\d+ more\)")
_SF_TOTAL = re.compile(r"of\s+([\d,]+)")  # "Results 1 – 25 of 120"


def _sf_state(terms: list[str]) -> str:
    """The state to hand the site's own location search ('Arizona' for 'AZ'), so openings
    elsewhere don't crowd the user's area off the pages read."""
    return next((name for name in US_STATES.values() if norm(name) in terms), "")


async def _successfactors(client: httpx.AsyncClient, cfg: Any, query: str, limit: int,
                          terms: list[str]) -> list[Listing]:
    """SuccessFactors career sites (Qorvo, Salt River Project) draw their search results as an
    HTML table or as tiles, a page at a time. Given a state, the site's own location search narrows them; it also
    finds openings whose first place is elsewhere ("Greensboro, NC +3 more")."""
    site = str(cfg["url"] if isinstance(cfg, dict) else cfg).rstrip("/")
    if "://" not in site:
        site = f"https://{site}"
    state = _sf_state(terms)
    url = f"{site}/search/"
    out: list[Listing] = []
    start = 0  # the next page's first row, by the rows the site drew (not the ones kept)
    for _ in range(SF_PAGES):
        params: dict[str, Any] = {"q": query, "startrow": start}
        if state:
            params["locationsearch"] = state
        r = await _send(client, "GET", url, params=params)
        _raise_for(r, url)
        batch, total, drawn = _parse_sf(r.text, site)
        if not start and not drawn and total is None:  # neither openings, nor how many, nor "no open positions"
            raise SearchError(f"No job list from {url}")
        start += drawn
        for listing in batch:
            if (state and _SF_MORE_SHOWN.search(listing.location)
                    and location_matches(listing.location, terms) is not True):
                # one of its other places is in the state, or the site wouldn't have listed it
                listing.location = f"{listing.location}; {state}"
        out.extend(batch)
        if not drawn or start >= (total if total is not None else limit) or len(out) >= limit:
            break
    return out


def _parse_sf(page: str, site: str) -> tuple[list[Listing], int | None, int]:
    """A SuccessFactors search page's openings, drawn as table rows (Qorvo's) or as tiles
    (Salt River Project's), each with its place and date; how many the search found; and how
    many rows the page drew (where the next page starts)."""
    soup = BeautifulSoup(page, "html.parser")
    if soup.select_one("#noresults") is not None:
        # "There are currently no open positions matching …": the jobs under it are the site's most
        # recent, of any kind (APS's, Rogers', Pfeiffer's and Freeport's, live, Oct 2026), not matches
        return [], 0, 0
    out: list[Listing] = []
    seen: set[str] = set()
    rows = soup.select("tr.data-row") or soup.select("li.job-tile")  # (a table's page with a few tiles: its rows)
    for row in rows:
        link = row.select_one("a.jobTitle-link[href]")
        if link is None:
            continue
        url = urljoin(site + "/", str(link["href"]))
        title = " ".join(link.get_text(" ", strip=True).split())
        if not title or url in seen:
            continue
        seen.add(url)
        cell = (row.select_one(".colLocation") or row.select_one(".jobLocation")
                or row.select_one('.section-field.location [id$="location-value"]'))
        if cell is not None:
            where = re.sub(r"\s+", " ", cell.get_text(" ", strip=True))
        else:  # a tile site that names its place by town and state fields
            where = ", ".join(" ".join(c.get_text(" ", strip=True).split()) for c in
                              row.select('.section-field.city [id$="-value"], .section-field.state [id$="-value"]'))
        more = _SF_MORE.search(where)
        if more:  # "Greensboro, NC, US, 27409 (+3 more)"
            where = f"{where[:more.start()].strip()} (+{more.group(1)} more)"
        when = (row.select_one(".colDate .jobDate") or row.select_one(".jobDate")
                or row.select_one('.section-field.date [id$="date-value"]'))
        job_id = re.search(r"/(\d+)/?(?:\?|$)", str(link["href"]))
        out.append(Listing(company="", title=title, url=url, location=where,
                           posted=posted_date(when.get_text(" ", strip=True)) if when is not None else "",
                           external_id=job_id.group(1) if job_id else "", ats="successfactors"))
    label = soup.select_one(".paginationLabel, #tile-search-results-label")  # "Showing 1 to 16 of 16 Jobs"
    total = _SF_TOTAL.search(label.get_text(" ", strip=True)) if label is not None else None
    return out, int(total.group(1).replace(",", "")) if total else None, len(rows)


# SuccessFactors' older career sites (career8.successfactors.com, Amkor): the page's script
# draws the job list (10 to a page, or 50 when asked), and its rows name no place.
SFCLASSIC_ROWS = "tr.jobResultItem"
SFCLASSIC_PER_PAGE = ("li.per_page select", "50")
SFCLASSIC_NEXT = "li.paginationArrowContainer.next > a"
SFCLASSIC_PLACE_PAGES = 30  # postings read for their place, per search


def sfclassic_page_url(cfg: Any) -> str:
    return (f"{cfg['site'].rstrip('/')}/career?company={cfg['company']}&career_ns=job_listing_summary"
            "&navBarLevel=JOB_SEARCH")


def sfclassic_posting_url(cfg: Any, req_id: str) -> str:
    """A posting's address without the session the list was drawn in (it opens on its own)."""
    return (f"{cfg['site'].rstrip('/')}/career?career_ns=job_listing&company={cfg['company']}&navBarLevel=JOB_SEARCH"
            f"&rcm_site_locale=en_US&career_job_req_id={req_id}&selected_lang=en_US")


def parse_sfclassic(page: str, cfg: Any) -> list[Listing]:
    """The openings on one page of an older SuccessFactors career site's job list."""
    out: list[Listing] = []
    for row in BeautifulSoup(page, "html.parser").select(SFCLASSIC_ROWS):
        link = row.select_one("a.jobTitle[href]")
        req = re.search(r"career_job_req_id=(\d+)", str(link["href"])) if link is not None else None
        if link is None or req is None:
            continue
        note = row.select_one(".noteSection")
        posted = re.search(r"Posted on (\d{1,2}/\d{1,2}/\d{4})", note.get_text(" ", strip=True)) if note else None
        out.append(Listing(company="", title=link.get_text(" ", strip=True),
                           url=sfclassic_posting_url(cfg, req.group(1)),
                           posted=posted_date(posted.group(1)) if posted else "", external_id=req.group(1),
                           ats="successfactors"))
    return out


async def sfclassic_search(pages_of: Callable[..., Awaitable[list[str]]], cfg: Any, query: str, found: list[Listing],
                           read: Callable[[str], Awaitable[str]] | None = None) -> None:
    """Search an older SuccessFactors career site (Amkor's): its whole list is read in the
    browser and titles are matched here. `pages_of` is BrowserSession.listing_pages. The rows
    say nothing of where a job is, so each match's posting is read for the place its text
    names ("based at our headquarters in Tempe, AZ")."""
    pages = await pages_of(sfclassic_page_url(cfg), SFCLASSIC_ROWS, per_page=SFCLASSIC_PER_PAGE,
                           next_button=SFCLASSIC_NEXT)
    known = {x.url for x in found}
    mine: list[Listing] = []
    for page in pages:
        for listing in parse_sfclassic(page, cfg):
            if listing.url not in known and title_matches(listing.title, query):
                known.add(listing.url)
                mine.append(listing)
    sem = asyncio.Semaphore(4)

    async def place(listing: Listing, read: Callable[[str], Awaitable[str]]) -> None:
        async with sem:
            try:
                listing.location = place_in_text(html_to_text(await read(listing.url)))
            except Exception:  # an unreadable posting stays "check the posting"
                return

    if mine:
        async with _reader(read) as reading:
            await asyncio.gather(*(place(x, reading) for x in mine[:SFCLASSIC_PLACE_PAGES]))
    found.extend(mine)


# Infor CloudSuite HCM job boards (Benchmark): the board's page asks for its postings 10 at a
# time, newest first, in its call's address ("pagesize=10").
INFOR_LIST = "JobPosting.JobSearchCardViewList"
INFOR_PAGE = 200
_STATE_BY_NAME = {name.lower(): code for code, name in US_STATES.items()}


def infor_rewrite(url: str) -> str:
    return re.sub(r"([?&]pagesize=)\d+", rf"\g<1>{INFOR_PAGE}", url)


async def infor_search(capture: Callable[..., Awaitable[Any]], cfg: Any, query: str, found: list[Listing]) -> None:
    """Search an Infor CloudSuite job board: the page's own call is asked for 200 postings
    (the newest; a board with more lists its oldest beyond those), and titles are matched
    here. `capture` is BrowserSession.capture_json."""
    data = await capture(cfg["url"], INFOR_LIST, rewrite_url=infor_rewrite)
    known = {x.url for x in found}
    found.extend(x for x in parse_infor(data) if x.url not in known and title_matches(x.title, query))


def _infor_place(value: str) -> str:
    """'Arizona:Tempe' -> 'Tempe, AZ'; 'MX:BC:Tijuana' -> 'Tijuana, BC, MX'."""
    parts = [p.strip() for p in value.split(":") if p.strip()]
    if len(parts) >= 2 and parts[0].lower() in _STATE_BY_NAME:
        return f"{parts[-1]}, {_STATE_BY_NAME[parts[0].lower()]}"
    return ", ".join(reversed(parts))


def parse_infor(data: Any) -> list[Listing]:
    view = data.get("dataViewSet") if isinstance(data, dict) else None
    out: list[Listing] = []
    for item in (view or {}).get("data") or []:
        fields = item.get("fields") if isinstance(item, dict) else None
        if not isinstance(fields, dict):
            continue

        def value(key: str) -> str:  # (called only in this pass of the loop)
            v = fields.get(key)  # noqa: B023
            return str(v.get("value") or "") if isinstance(v, dict) else ""

        title = value("Description").strip()
        # the card's link to the posting: <a href="https://CSS-...COM:443/hcm/Jobs/navigation/JobPosting...">
        link = re.search(r'href="([^"]+)"', value("_op_JobPostingCardViewLabelLinkBack_spc_translation_cp_"))
        if not title or not link:
            continue
        parts = urlsplit(html.unescape(link.group(1)))
        begin = value("PostingDateRange_prd_Begin")
        out.append(Listing(company="", title=title,
                           url=urlunsplit(("https", parts.hostname or "", parts.path, parts.query, "")),
                           location=_infor_place(value("LocationOfJob")),
                           posted=f"{begin[:4]}-{begin[4:6]}-{begin[6:8]}" if re.fullmatch(r"\d{8}", begin) else "",
                           external_id=value("JobId") or value("JobRequisition"), ats="infor"))
    return out


class _TooMany(NoPlaceFilter):
    """More openings in the area than a read by place takes."""


class _NewSearchOff(Exception):
    """An Eightfold site whose newer search is switched off."""


EIGHTFOLD_PAGE = 10  # openings an Eightfold search answers with at once
EIGHTFOLD_WHOLE = 50  # a title that finds this many openings or fewer, wherever they are, is read whole, never by place


async def _eightfold(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """An Eightfold site's openings for one title. For one state, an hourly employer's site is sent the state. Any
    other's (_TITLE_FIRST) is asked for the title without the place first, and where EIGHTFOLD_WHOLE openings or fewer
    are found they are read, and that is all. With more, asking for the state's own is cheaper, but its answer holds no
    opening that names no state (remote, the country). So the title's own pages are read (of more than AREA_SCAN, the
    state's openings and then as many of these as the same requests allow), unless a read of them this week showed that
    each names its state (a fact) and the first page still shows no other. A title never takes more requests than
    reading its first AREA_SCAN openings.
    A state's answer of none, or of openings elsewhere, may be a filter that doesn't work: the first title is then
    read without it, the others by the page already read. Every opening read is also put in the notes' "rows", kept
    where a later request fails."""
    host, domain = cfg["host"], cfg["domain"]
    api = f"https://{host}/api/pcsx/search"
    headers = {"Accept": "application/json", "Referer": f"https://{host}/careers"}
    notes = _NOTES.get()
    if notes is None:
        notes = {}
    rows: list[Listing] = notes.setdefault("rows", [])
    if terms:  # its openings in the area can be far down the list
        limit = max(limit, AREA_SCAN)

    async def page(place: str, start: int) -> tuple[list[Listing], int]:
        # the openings from `start` on, and how many there are in all
        params = {"domain": domain, "query": query, "location": place, "start": start}
        r = await _send(client, "GET", api, params=params, headers=headers)
        if ONE_TRY.get() and (r.headers.get("cf-mitigated") or r.status_code in (401, 429)):
            _raise_for(r, api)  # (a challenge or a refusal ends it: never on to the older search)
        if r.status_code == 403 and "not enabled" in r.text:  # Insight's: "PCSX is not enabled for this user"
            raise _NewSearchOff
        _raise_for(r, api)
        data = _json(r, api)
        total = (data.get("data") or {}).get("count") if isinstance(data.get("data"), dict) else data.get("count")
        batch = parse_eightfold(data, host)
        rows.extend(batch)
        notes["answered"] = True
        return batch, int(total or 0)

    async def read_on(out: list[Listing], total: int, place: str = "", most: int = limit) -> list[Listing]:
        # an answer whose first page is `out`, read to its end, `most` at most
        last = out
        while last and len(out) < min(total, most) and not ONE_TRY.get():
            last, total = await page(place, len(out))
            out.extend(last)
        return out[:most]

    states = _area_states(terms) if not ONE_TRY.get() else set()
    try:
        if len(states) != 1:
            return await read_on(*await page("", 0))
        code = next(iter(states))
        state, state_terms = f"{US_STATES[code]}, United States", location_terms(code)
        facts = _FACTS.get()
        ignores, none_there = f"eightfold|{host}|{domain}|{code}", f"eightfold-none|{host}|{domain}|{code}|{query}"
        broken = notes.get("broken") or bool(facts and facts.get(ignores))
        found: list[Listing] | None = None  # (the title's openings wherever they are, as far as they are read)
        total, pages = 0, limit // EIGHTFOLD_PAGE
        failure: Exception | None = None
        all_placed = f"eightfold-placed|{host}|{domain}|{query.casefold()}"
        read_more = False  # (the title's further pages may hold openings that name no state)

        def placeless(rows: list[Listing]) -> bool:
            return any(location_matches(x.location, state_terms) is None for x in rows)

        async def own_pages(most: int) -> list[Listing]:
            # the title's own openings, `most` at most; that none is without a state is remembered for a week
            got = await read_on(found or [], total, most=most)
            if facts and not placeless(got):
                facts.put(all_placed, True)
            return got
        if _TITLE_FIRST.get() and not notes.get("no_title_first"):
            try:
                found, total = await page("", 0)
            except (SearchError, httpx.TransportError) as e:
                # (a site that can't be reached, or has said nothing at all in this search, is down: its error, with no
                # request more. One that answered with an error may still answer for the state)
                if (getattr(e, "status", None) in REFUSED or isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
                        or isinstance(e, httpx.TransportError) and not notes.get("answered")):
                    raise
                failure = e  # (the state's openings are asked for all the same, and listed; the others' alone are)
                notes["no_title_first"] = notes["scanned"] = True
            else:
                if total <= max(len(found), EIGHTFOLD_WHOLE):
                    return await read_on(found, total)
                read_more = placeless(found) or not (facts and facts.get(all_placed))
                if read_more and total <= limit:
                    found = await own_pages(total)
                    if facts and not any(location_matches(x.location, state_terms) for x in found):
                        facts.put(none_there, True)  # (a state's "none" for this title is believed this week)
                    return found
                pages = -(-min(total, limit) // EIGHTFOLD_PAGE) - 1  # (what is left of the title's own pages)

        elsewhere = False
        if not broken:
            here, there = await page(state, 0)
            inside = sum(location_matches(x.location, state_terms) is not False for x in here)
            elsewhere = inside * 2 < len(here)  # (most of them, or all, are not in the state)
            if here and not elsewhere:
                here = await read_on(here, there, state, min(limit, pages * EIGHTFOLD_PAGE))
                if failure:
                    raise failure
                if found and read_more:
                    left = pages - -(-len(here) // EIGHTFOLD_PAGE)
                    found = await own_pages(len(found) + left * EIGHTFOLD_PAGE)
                return [x for x in here if location_matches(x.location, state_terms) is not False] + (found or [])
        if failure:
            raise failure
        left = 0 if broken else EIGHTFOLD_PAGE  # (the state's request, in the place of the title's last page)
        if notes.get("scanned") or not broken and not elsewhere and facts and facts.get(none_there):
            return await own_pages(limit - left) if found and read_more else found or []
        # (the filter gave nothing, or openings elsewhere: the title read without it, for the first title alone)
        notes["scanned"] = True
        if found is None:
            found, total, left = *await page("", 0), 0
        found = await own_pages(limit - left)
        if elsewhere or not broken and any(location_matches(x.location, state_terms) for x in found):
            notes["broken"] = True  # (it has openings there: the filter doesn't find them)
            if facts:
                facts.put(ignores, True)
        elif facts and not broken:
            facts.put(none_there, True)  # (it said none and there were none: believed for a week, and still asked)
        return found
    except _NewSearchOff:
        return await _eightfold_v2(client, host, domain, query, limit, terms)


async def _eightfold_v2(client: httpx.AsyncClient, host: str, domain: str, query: str, limit: int,
                        terms: list[str]) -> list[Listing]:
    """Eightfold's older search (/api/apply/v2/jobs), for a site whose newer one is switched off
    (Insight Enterprises', Oct 2026): 10 openings a page, filtered to a state when the search
    is in one."""
    api = f"https://{host}/api/apply/v2/jobs"
    state = icims_state(terms)
    if terms and not state:
        limit = max(limit, AREA_SCAN)
    out: list[Listing] = []
    start = 0
    while len(out) < limit:
        params = {"domain": domain, "query": query, "start": start, "num": 10,
                  **({"location": US_STATES[state]} if state else {})}
        r = await _send(client, "GET", api, params=params, headers={"Accept": "application/json"})
        _raise_for(r, api)
        data = _json(r, api)
        positions = data.get("positions") or []
        start += len(positions)
        batch = []
        for p in positions:
            if not p.get("name") or not p.get("id"):
                continue
            places = [", ".join(x.strip() for x in str(place).split(",")) for place in p.get("locations") or []]
            batch.append(Listing(company="", title=str(p["name"]).strip(), ats="eightfold",
                                 url=p.get("canonicalPositionUrl") or f"https://{host}/careers/job/{p['id']}",
                                 location="; ".join(places) or str(p.get("location") or ""),
                                 posted=posted_date(p.get("t_create")),
                                 external_id=str(p.get("display_job_id") or p.get("ats_job_id") or p["id"])))
        out.extend(batch)
        if not positions or start >= int(data.get("count") or 0) or ONE_TRY.get():
            break
    return out[:limit]


SMARTRECRUITERS_PAGE = 100  # the most its API answers at once


async def _smartrecruiters(client: httpx.AsyncClient, cfg: Any, query: str, limit: int,
                           terms: list[str]) -> list[Listing]:
    api = f"https://api.smartrecruiters.com/v1/companies/{cfg}/postings"
    found: list[dict[str, Any]] = []
    if terms:  # the area is filtered here, after the search: its openings can be far down the list
        limit = max(limit, AREA_SCAN)
    while len(found) < limit:  # a page at a time: the area's openings can be past the first
        r = await _send(client, "GET", api, params={"q": query, "limit": SMARTRECRUITERS_PAGE, "offset": len(found)})
        _raise_for(r, api)
        data = _json(r, api)
        page = data.get("content") or []
        found += page
        if not page or len(found) >= int(data.get("totalFound") or 0):
            break
    out = []
    for p in found:
        loc = p.get("location") or {}
        where = ", ".join(x for x in [loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()] if x)
        out.append(Listing(
            company="", title=p.get("name") or "", url=f"https://jobs.smartrecruiters.com/{cfg}/{p.get('id')}",
            location=where, posted=(p.get("releasedDate") or "")[:10],
            external_id=p.get("refNumber") or p.get("id") or "", ats="smartrecruiters",
            **said_workplace(smartrecruiters_workplace(loc)),
            employment_type=str((p.get("typeOfEmployment") or {}).get("label") or ""),  # ("Full-time")
        ))
    return out[:limit]


def _oracle_url(host: str, site: str, asked: str) -> str:
    """The address of the career site's own search (`asked`: its limit, offset and what to search for)."""
    facets = "%3B".join(["WORK_LOCATIONS", "WORKPLACE_TYPES", "TITLES", "CATEGORIES", "ORGANIZATIONS",
                         "POSTING_DATES", "FLEX_FIELDS", "LOCATIONS"])
    return (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
            "&expand=requisitionList.workLocation,requisitionList.otherWorkLocations,"
            "requisitionList.secondaryLocations,flexFieldsFacet.values,"
            f"requisitionList.requisitionFlexFields&finder=findReqs;siteNumber={site},facetsList={facets},{asked}")


def _oracle_near(home: Place, miles: float) -> str:
    return f"latitude={round(home.lat, 4)},longitude={round(home.lon, 4)},radius={miles:g},radiusUnit=MI,"


async def oracle_area_count(block: Any, home: Place, miles: float,
                            client: httpx.AsyncClient | None = None) -> int | None:
    """How many openings an Oracle site says it has within `miles` of `home`, by one request (None where it can't be
    asked or doesn't say it searched there). For the live check: a site that kept none, though it has openings in the
    area, lost them on the way (AutoZone's, whose list of places didn't name Arizona, Dec 2026)."""
    api = _oracle_url(block["host"], block["site"], f"limit=1,{_oracle_near(home, miles)}sortBy=POSTING_DATES_DESC")
    own = client is None
    client = client or _plain_client()
    try:
        r = await _send(client, "GET", api, headers={"Accept": "application/json"})
        _raise_for(r, api)
        answer = _json(r, api)
    finally:
        if own:
            await client.aclose()
    return _oracle_total(answer) if _said_back(answer, (home, miles)) else None


async def _oracle(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """An Oracle site's openings: by place once, with no keyword, for an hourly employer (_ONCE: _oracle_by_place), else
    for one title, ORACLE_MOST at once (AREA_SCAN in all), wherever they are: remote and country-wide ones too. Where a
    title of an employer that isn't hourly (_TITLE_FIRST) finds more than that, its openings in the area are also read
    by place, once for all its titles, in no more requests than the titles save (each was read ORACLE_PAGE at a time).
    Every opening read is also put in the notes' "rows", kept where a later request fails."""
    # The same request the career site's own search makes (copied from a live probe), relevance-ranked; the keyword is
    # ignored if the finder differs. By place, each answer must say back what was asked: one that doesn't is never read
    # (the newest openings of the whole country).
    host, site = cfg["host"], cfg["site"]
    keyword = query.replace('"', "").strip()
    notes = _NOTES.get()
    if notes is None:
        notes = {}
    rows: list[Listing] = notes.setdefault("rows", [])
    asked = 0  # (this title's requests so far)

    async def ask(offset: int, narrow: str | None, most: int = ORACLE_PAGE) -> dict[str, Any]:
        # `narrow`: the place asked for, "" for none, and no keyword (the posting dates' order); None: by title
        nonlocal asked
        asked += 1
        at = f"offset={offset}," if offset else ""  # the first page as the career site asks for it
        rest = (f"{narrow}sortBy=POSTING_DATES_DESC" if narrow is not None else
                f"keyword={quote(chr(34) + keyword + chr(34), safe='')},"
                f"sortBy={'RELEVANCY' if keyword else 'POSTING_DATES_DESC'}")
        api = _oracle_url(host, site, f"limit={most},{at}{rest}")
        r = await _send(client, "GET", api, headers={"Accept": "application/json"})
        _raise_for(r, api)
        return _json(r, api)

    if _ONCE.get():
        return await _oracle_by_place(ask, host, site, terms)
    # (a title's openings in the area can be past the first page. Add an employer's one request is as it always was)
    size = ORACLE_MOST if terms and not ONE_TRY.get() else ORACLE_PAGE
    if terms:
        limit = max(limit, AREA_SCAN)
    out: list[Listing] = []
    while True:
        answer = await ask(len(out), None, size)
        page = _oracle_listings(answer, host, site)
        out.extend(page)
        rows.extend(page)
        total = _oracle_total(answer)
        if (len(page) < ORACLE_PAGE or total is not None and len(out) >= total or len(out) >= limit or ONE_TRY.get()):
            break
    if not _TITLE_FIRST.get():
        return out[:limit]
    # (the requests its titles took before, ORACLE_PAGE at a time, less those they took now)
    spare = notes["spare"] = notes.get("spare", 0) + max(1, -(-min(total or len(out), limit) // ORACLE_PAGE)) - asked
    if total is None or total <= len(out) or spare < 1 or notes.get("placed"):
        return out[:limit]
    notes["placed"] = True  # (asked for once, whatever it gives)
    asked = 0
    try:
        there = await _oracle_by_place(ask, host, site, terms, lambda: spare - asked)
    except NoPlaceFilter:
        there = []
    finally:
        notes["spare"] -= asked
    return there + out[:limit]


def _oracle_total(answer: dict[str, Any]) -> int | None:
    for item in answer.get("items") or []:
        if item.get("TotalJobsCount"):
            return int(item["TotalJobsCount"])
    return None


def _said_back(answer: dict[str, Any], near: tuple[Place, float]) -> bool:
    """Whether an answer says it searched around the latitude and the distance asked."""
    home, miles = near
    for item in answer.get("items") or []:
        try:
            if (abs(float(item["Latitude"]) - round(home.lat, 4)) < 1e-4 and abs(float(item["Radius"]) - miles) < 1e-6):
                return True
        except (KeyError, TypeError, ValueError):
            continue
    return False


async def _oracle_by_place(ask: Callable[..., Awaitable[dict[str, Any]]], host: str, site: str, terms: list[str],
                           spare: Callable[[], int] | None = None) -> list[Listing]:
    """Every opening an Oracle site has around the home town, or else in the state, ORACLE_PAGES pages of
    ORACLE_MOST at most (NoPlaceFilter past that, and where neither can be asked: it's then searched by title). An
    hourly employer's that can't be read for the state, with no distance set, is asked for what is within HOME_AREA of
    the home town first (left in _SO_FAR). `spare`: the requests it may still make, where that is fewer."""
    near, facts, home, once = _NEAR.get(), _FACTS.get(), _HOME.get(), _ONCE.get()
    spare = spare or (lambda: ORACLE_PAGES)
    # (an employer that isn't hourly, with more than is read by place: asked by title alone for a week)
    big = f"oracle-big|{host}|{site}|{json.dumps(sorted(terms))}|{f'{near[0].label} {near[1]:g}' if near else ''}"
    if not once and facts and facts.get(big):
        raise NoPlaceFilter(f"{host} has more openings there than are read by place")
    try:
        return await _oracle_place(ask, host, site, terms, spare)
    except NoPlaceFilter as no:
        if not once and facts and isinstance(no, _TooMany):
            facts.put(big, True)
        if once and near is None and home is not None:
            try:
                await _oracle_around(ask, host, site, (home, HOME_AREA), spare)
            except (httpx.ConnectError, httpx.ConnectTimeout):  # (no site there to answer its titles either)
                raise
            except Exception as e:  # (it can't be asked so, or has too many there: its titles say the rest)
                if getattr(e, "status", None) in REFUSED:
                    raise
        raise


async def _oracle_around(ask: Callable[..., Awaitable[dict[str, Any]]], host: str, site: str,
                         near: tuple[Place, float], spare: Callable[[], int]) -> list[Listing] | None:
    """The openings an Oracle site has within the miles of a town, or None where it doesn't say it searched there."""
    facts, key = _FACTS.get(), f"oracle-radius|{host}|{site}"
    if facts and facts.get(key):
        return None
    found = await _oracle_pages(ask, host, site, _oracle_near(*near), lambda a: _said_back(a, near), spare,
                                placed_by=True)
    if found is None and facts:
        facts.put(key, True)  # (a site that doesn't say it searched there: not asked so again for a week)
    return found


async def _oracle_place(ask: Callable[..., Awaitable[dict[str, Any]]], host: str, site: str, terms: list[str],
                        spare: Callable[[], int]) -> list[Listing]:
    """_oracle_by_place's two ways: around the home town, or by the state's own value."""
    near, facts = _NEAR.get(), _FACTS.get()
    if near is not None and (found := await _oracle_around(ask, host, site, near, spare)) is not None:
        return found
    key = f"oracle-state|{host}|{site}|{json.dumps(sorted(_area_states(terms)))}"
    if facts and facts.get(key) or len(_area_states(terms)) != 1:
        raise NoPlaceFilter(f"{host} has no filter for {' or '.join(terms)}")
    if spare() < 2:  # (its places, and a page of openings)
        raise NoPlaceFilter(f"{host} was asked as often as its titles were")
    place_id = _oracle_place_id((await ask(0, "")).get("items") or [], terms)
    found = None
    if place_id:
        found = await _oracle_pages(
            ask, host, site, f"selectedLocationsFacet={quote(place_id, safe='')},",
            lambda a: any(isinstance(i, dict) and str(i.get("SelectedLocationsFacet") or "").strip() == place_id
                          for i in a.get("items") or []), spare)
    if found is None:
        if facts:
            facts.put(key, True)
        raise NoPlaceFilter(f"{host} has no filter for {' or '.join(terms)}")
    return found


async def _oracle_pages(ask: Callable[..., Awaitable[dict[str, Any]]], host: str, site: str, narrow: str,
                        holds: Callable[[dict[str, Any]], bool], spare: Callable[[], int],
                        placed_by: bool = False) -> list[Listing] | None:
    """Every page of a search by place (`narrow`), or None where an answer doesn't say it did what was asked (`holds`).
    As many pages as `spare` allows, ORACLE_PAGES at most: _TooMany where it has more, after the first, or for an hourly
    employer the ORACLE_NEWEST newest openings there (in _SO_FAR). `placed_by`: a row that names only the United
    States is placed by its own coordinates."""
    out: list[Listing] = []
    notes, so_far = _NOTES.get(), _SO_FAR.get()
    pages, over = min(ORACLE_PAGES, spare()), ""
    for _ in range(pages):
        answer = await ask(len(out), narrow, ORACLE_MOST)
        if not holds(answer):
            return None
        total = _oracle_total(answer)
        page = _oracle_listings(answer, host, site, placed_by)
        # (by what the first page really held: a site may give fewer than the ORACLE_MOST asked for)
        if not out and total is not None and total > pages * (len(page) or ORACLE_MOST):
            over = f"{host} has {total} openings there, more than are read by place"
            if so_far is None or not _ONCE.get():
                raise _TooMany(over)
        if not over:
            _counted(total)
        out.extend(page)
        if so_far is not None:
            so_far.extend(page)
        elif notes is not None:
            notes.setdefault("rows", []).extend(page)
        if not page or (len(out) >= (ORACLE_NEWEST if over else total) if total is not None
                        else len(page) < ORACLE_MOST) or ONE_TRY.get():
            break
    if over:
        if notes is not None:
            notes["newest"] = True  # (its other openings there weren't read: an old one of a title may be among them)
        raise _TooMany(over)
    return out


def _oracle_place_id(items: list[Any], terms: list[str]) -> str:
    """The id of the site's own value for the one state the terms name ("AZ, United States": the state's code or
    name and then the country, nothing else: never a town whose name holds the letters, nor Georgia the country), or
    "" when the terms name no one state or the site's places (the first answer's locationsFacet) have no such
    value."""
    states = _area_states(terms)
    if len(states) != 1:
        return ""
    code = next(iter(states))
    wanted = {code.lower(), norm(US_STATES[code])}
    for item in items:
        for value in (item.get("locationsFacet") or []) if isinstance(item, dict) else []:
            if not isinstance(value, dict) or not value.get("Id"):
                continue
            named = re.fullmatch(r"\s*([^,]+?)\s*,\s*united states(?: of america)?\s*",
                                 str(value.get("Name") or ""), flags=re.I)
            if named and norm(named.group(1)) in wanted:
                return str(value["Id"]).strip()
    return ""


ORACLE_PAGE = 25  # the openings the career site asks for at once
ORACLE_MOST = 200  # ... and a search here (it answers 200: Fry's, Dec 2026)
ORACLE_PAGES = 8  # pages of ORACLE_MOST read by place; a site with more is searched by title
ORACLE_NEWEST = 400  # ... an hourly employer's beside the newest of them, read all the same
# Openings read per search when the site's own search can't take the area, so only some of
# what it finds are in it (onsemi lists 200+ technicians, Micron 250+)
AREA_SCAN = 200


def _oracle_coordinates(req: dict[str, Any]) -> str:
    """The town nearest a requisition's own work location's coordinates ("Mesa, AZ"), "" where it has none."""
    from . import places  # (places reads this module)

    for loc in req.get("workLocation") or []:
        if isinstance(loc, dict) and loc.get("Latitude") is not None and loc.get("Longitude") is not None:
            with contextlib.suppress(TypeError, ValueError):
                return places.nearest(float(loc["Latitude"]), float(loc["Longitude"]))
    return ""


def _oracle_listings(data: dict[str, Any], host: str, site: str, placed_by: bool = False) -> list[Listing]:
    out = []
    for item in data.get("items") or []:
        for req in item.get("requisitionList") or []:
            places = [req.get("PrimaryLocation") or ""] + _oracle_places(req)
            location = _merge_places(places)
            if placed_by and norm(location) in ("united states", "us", "usa"):
                location = _oracle_coordinates(req) or location
            out.append(Listing(
                company="", title=req.get("Title") or "",
                url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{req.get('Id')}",
                location=location, posted=req.get("PostedDate") or "",
                external_id=str(req.get("Id") or ""), ats="oracle_hcm",
                # (a requisition's own field where the site gives it: ORA_ON_SITE, ORA_HYBRID, ORA_REMOTE)
                **said_workplace(req.get("WorkplaceTypeCode") or req.get("WorkplaceType")),
            ))
    return out


def _merge_places(places: list[str]) -> str:
    """"Scottsdale, AZ, United States" and "Scottsdale, AZ, US" are one place; "Peoria, IL"
    and "Peoria, AZ" are two."""
    kept: dict[str, str] = {}
    cities: set[str] = set()  # cities named with their state
    for place in places:
        parts = [norm(x) for x in place.split(",")]
        key = " ".join(parts[:2]) if len(parts) > 1 else parts[0]  # its city and its state
        if len(parts) > 1:
            cities.add(parts[0])
        if key and key not in kept:
            kept[key] = place
    # "Phoenix" beside "Phoenix, AZ, US" is the same place, said with less
    return "; ".join(p for k, p in kept.items() if "," in p or k not in cities)


def _oracle_places(req: dict[str, Any]) -> list[str]:
    """A requisition's other places (the search asks for them). The primary location is
    sometimes just "United States", and a job can also be at sites other than the primary."""
    places = []
    for key in ("secondaryLocations", "workLocation", "otherWorkLocations"):
        for loc in req.get(key) or []:
            if not isinstance(loc, dict):
                continue
            parts = [str(loc[k]) for k in ("TownOrCity", "Region2", "Country") if loc.get(k)]
            name = loc.get("Name") or ", ".join(parts) or loc.get("LocationName")
            if name:
                places.append(str(name))
    return places


# ----------------------------------------------------------------- Paylocity job boards (AGS)
PAYLOCITY_HOST = "recruiting.paylocity.com"
_PAYLOCITY_DATA = re.compile(r"\bwindow\.pageData\s*=\s*(?=\{)")


def _paylocity_place(loc: Any) -> str:
    """An opening's place from its JobLocation: the city, else its metro area ("Las Vegas" for a field technician
    working from home there), then the state, unless the metro already says it ("Las Vegas, NV")."""
    if not isinstance(loc, dict):
        return ""
    where = str(loc.get("City") or loc.get("Metro") or "").strip()
    state = str(loc.get("State") or "").strip()
    if where and state and not re.search(rf",\s*{re.escape(state)}$", where, re.I):
        where = f"{where}, {state}"
    return where or state


def parse_paylocity(page: str) -> list[Listing]:
    """A Paylocity board's openings, from the page's data (`window.pageData = {...}`, its Jobs: each with a place
    that may be missing, and a posting's own page). None there is an empty board; no data, or a Jobs that isn't a
    list, is a page the parser no longer reads."""
    m = _PAYLOCITY_DATA.search(page)
    try:
        data, _ = json.JSONDecoder().raw_decode(page, m.end()) if m else (None, 0)
    except ValueError:
        data = None
    jobs = data.get("Jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise SearchError("No job list in the Paylocity board's page (its window.pageData has no Jobs)")
    out: list[Listing] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title, jid = str(job.get("JobTitle") or "").strip(), str(job.get("JobId") or "").strip()
        if not title or not jid.isdigit():
            continue
        place = _paylocity_place(job.get("JobLocation"))
        remote = job.get("IsRemote") is True
        out.append(Listing(company="", title=title, ats="custom", external_id=jid,
                           url=f"https://{PAYLOCITY_HOST}/Recruiting/Jobs/Details/{jid}",
                           location=place or ("Remote" if remote else ""), posted=posted_date(job.get("PublishedDate")),
                           **(wplace.fields("remote", True) if remote else {})))
    return out


async def _paylocity(client: httpx.AsyncClient, cfg: Any, query: str, limit: int, terms: list[str]) -> list[Listing]:
    """Paylocity's job boards (recruiting.paylocity.com/recruiting/jobs/All/<id>/<name>, AGS's) hold every opening
    in one page's data; the board's address is the block (a block without one fails loudly). Titles are matched here."""
    url = str(cfg["url"] if isinstance(cfg, dict) else cfg).strip()
    if httpx.URL(url).host != PAYLOCITY_HOST:
        raise SearchError(f"{url!r} isn't a {PAYLOCITY_HOST} board address")
    return _titled(parse_paylocity(await _board_page(client, url)), query)


# ------------------------------------------------------------ Google's own careers site (the Henderson data center)
GOOGLE_RESULTS = "https://www.google.com/about/careers/applications/jobs/results/"
_GOOGLE_DATA = re.compile(r"AF_initDataCallback\(\{key: 'ds:1',[^{\[]*?\bdata:\s*")


def _google_slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _google_wants(place: str) -> tuple[str, str]:
    """The city and state a block's place names ("Henderson, NV, USA": ("henderson", "nv"))."""
    parts = [p.strip().lower() for p in place.split(",") if p.strip()]
    return (parts[0] if parts else "", parts[1].split()[0] if len(parts) > 1 else "")


def parse_google_careers(page: str, place: str) -> list[Listing]:
    """The openings on Google's careers results page (its data, `AF_initDataCallback({key: 'ds:1', ... data:
    [[job, ...], null, total, page size]})`) that name `place` ("Henderson, NV, USA") among their places: each job
    is an array with its id [0], title [1], places [9] and when it was posted [12]. Any shape this doesn't expect is
    said, not read as none."""
    m = _GOOGLE_DATA.search(page)
    try:
        data, _ = json.JSONDecoder().raw_decode(page, m.end()) if m else (None, 0)
    except ValueError:
        data = None
    total = data[2] if isinstance(data, list) and len(data) > 2 and isinstance(data[2], int) else None
    jobs = data[0] if isinstance(data, list) and data else None
    if jobs is None and total == 0:  # (a place with no openings: the list is null, its total 0)
        jobs = []
    if not isinstance(jobs, list):
        raise SearchError("No job list in Google's careers page (its data 'ds:1' isn't a list of openings)")
    city, state = _google_wants(place)
    out: list[Listing] = []
    for job in jobs:
        if not isinstance(job, list) or len(job) < 10 or not isinstance(job[9], list):
            raise SearchError("No job list in Google's careers page (an opening in it isn't shaped as expected)")
        title, jid = str(job[1] or "").strip(), str(job[0] or "").strip()
        if not title or not jid.isdigit():
            raise SearchError("No job list in Google's careers page (an opening in it has no id or title)")
        named = []
        for loc in job[9]:
            text = str(loc[0] if isinstance(loc, list) and loc else loc or "")
            parts = [x.strip() for x in text.split(",")]
            states = [p.split()[0].lower() for p in parts[1:] if p]
            if parts and parts[0].lower() == city and (not state or state in states):
                named.append(", ".join(parts[:2]))
        if not named:
            continue
        stamp = job[12] if len(job) > 12 and isinstance(job[12], list) and job[12] else None
        out.append(Listing(company="", title=title, ats="custom", external_id=jid, location=named[0],
                           url=f"{GOOGLE_RESULTS}{jid}-{_google_slug(title)}",
                           posted=posted_date(stamp[0]) if stamp and isinstance(stamp[0], int) else "",
                           notes=[f"Google lists {total} openings for the place; only the first page's {len(jobs)} "
                                  "are read"] if total is not None and total > len(jobs) else []))
    return out


async def _google_careers(client: httpx.AsyncClient, cfg: Any, query: str, limit: int,
                          terms: list[str]) -> list[Listing]:
    """Google's own careers site: one request for the one place the block names (`location: "Henderson, NV, USA"`),
    whose results page carries its openings as data. Its robots.txt disallows the paged forms (?page=), so only that
    first page is ever read; a place with more openings than a page holds says so on each. Asked once, no retries,
    and a bot check (Google's /sorry/ page) ends the search: it is never got around."""
    place = str(cfg["location"] if isinstance(cfg, dict) else cfg).strip()
    if not place:
        raise SearchError("The google_careers search names no location")
    url = f"{GOOGLE_RESULTS}?" + urlencode({"location": place})
    r = await client.request("GET", url)
    _heard()
    if "/sorry/" in r.url.path or r.status_code == 429:
        raise SearchError("www.google.com answered with a bot check; search it on its own page", status=403)
    _raise_for(r, url)
    return _titled(parse_google_careers(r.text, place), query)


SEARCHERS: dict[str, Callable[[httpx.AsyncClient, Any, str, int, list[str]], Awaitable[list[Listing]]]] = {
    "workday": _workday,
    "greenhouse": _greenhouse,
    "lever": _lever,
    "eightfold": _eightfold,
    "smartrecruiters": _smartrecruiters,
    "oracle": _oracle,
    "applicantstack": _applicantstack,
    "successfactors": _successfactors,
    "taleo": _taleo,
    "talemetry": _talemetry,
    "phoenixchildrens": _phoenixchildrens,
    "jibe": _jibe,
    "talentbrew": _talentbrew,
    "careerpages": _careerpages,
    "jobvite": _jobvite,
    "neogov": _neogov,
    "amazon": _amazon,
    "randstad": _randstad,
    "mcloud": _mcloud,
    "kpmg": _kpmg,
    "avature": _avature,
    "csod": _csod,
    "phenom": _phenom,
    "paylocity": _paylocity,
    "google_careers": _google_careers,
}


@dataclass(frozen=True)
class SearchRule:
    """What one search kind reads from its block in an employer list, and how each part is used: the one table a
    list-updates pack's blocks are checked against (datapack.py), kept in step with the searchers by
    tests/test_datapack.py (every kind here, every field its `readers` read, every host their requests go to).

    A block is `text` (one string of that field kind), `many` (a list of them) or `fields` (a mapping of these names to
    field kinds, `required` among them). Field kinds, as datapack checks them: "url" (an https address, its host
    checked), "query_url" (one, with `{query}` where the words go), "host" (a host name the requests go to), "label"
    (the first label of a host under `label_domain`), "segment" (a token put in a path or a query on a fixed host),
    "words" (a place's name, a query's value), "domain" (a domain name sent as a query's value, never a host asked),
    "mcloud" (a company's id, sent as a query's value), "digits", "whole", "number", "radius", "country", "lang",
    "state", "states" (a state's code to a whole number), "path" (a path a page's own call is told apart by). `hosts`:
    the fixed hosts its requests go to whatever the block says."""
    readers: tuple[str, ...]  # the functions here that read the block
    text: str | None = None
    many: str | None = None
    fields: tuple[tuple[str, str], ...] = ()
    required: frozenset[str] = frozenset()
    hosts: tuple[str, ...] = ()
    label_domain: str | None = None


SEARCH_RULES: dict[str, SearchRule] = {
    "workday": SearchRule(("_workday",), text="url", many="url"),
    "greenhouse": SearchRule(("_greenhouse",), text="segment",
                             hosts=("boards-api.greenhouse.io", "job-boards.greenhouse.io")),
    "lever": SearchRule(("_lever",), text="segment", hosts=("api.lever.co",)),
    "smartrecruiters": SearchRule(("_smartrecruiters",), text="segment",
                                  hosts=("api.smartrecruiters.com", "jobs.smartrecruiters.com")),
    "applicantstack": SearchRule(("_applicantstack",), text="label", label_domain="applicantstack.com"),
    "icims": SearchRule(("icims_page_url", "icims_search"), text="label", label_domain="icims.com"),
    "eightfold": SearchRule(("_eightfold", "eightfold_page_url"), fields=(("host", "host"), ("domain", "domain")),
                            required=frozenset({"host", "domain"})),
    "oracle": SearchRule(("_oracle",), fields=(("host", "host"), ("site", "segment")),
                         required=frozenset({"host", "site"})),
    "successfactors": SearchRule(("_successfactors",), text="url", fields=(("url", "url"),),
                                 required=frozenset({"url"})),
    "taleo": SearchRule(("_taleo",), fields=(("host", "host"), ("section", "segment"), ("portal", "digits")),
                        required=frozenset({"host", "portal"})),
    "talemetry": SearchRule(("_talemetry",), text="url"),
    "phoenixchildrens": SearchRule(("_phoenixchildrens",), text="url"),
    "jibe": SearchRule(("_jibe",), text="host"),
    "talentbrew": SearchRule(("_talentbrew",), fields=(("host", "host"), ("org", "whole")),
                             required=frozenset({"host", "org"})),
    "careerpages": SearchRule(("_careerpages",), fields=(("url", "url"), ("state", "state")),
                              required=frozenset({"url"})),
    "jobvite": SearchRule(("_jobvite",), text="segment", hosts=("jobs.jobvite.com",)),
    "neogov": SearchRule(("_neogov",), text="segment", fields=(("agency", "segment"), ("place", "words")),
                         required=frozenset({"agency"}), hosts=("www.governmentjobs.com",)),
    "amazon": SearchRule(("_amazon",), fields=(("loc_query", "words"), ("latitude", "number"),
                                               ("longitude", "number"), ("radius", "radius")),
                         hosts=("www.amazon.jobs",)),
    "randstad": SearchRule(("_randstad",), text="url"),
    "mcloud": SearchRule(("_mcloud",), text="mcloud", fields=(("company", "mcloud"),), required=frozenset({"company"}),
                         hosts=("jobsapi-google.m-cloud.io",)),
    "kpmg": SearchRule(("_kpmg",), text="words", many="words", hosts=("www.kpmguscareers.com",)),
    "avature": SearchRule(("_avature",), fields=(("url", "url"), ("state_field", "whole"), ("states", "states")),
                          required=frozenset({"url", "state_field"})),
    "csod": SearchRule(("_csod",), text="url"),
    "phenom": SearchRule(("_phenom",), text="host", fields=(("host", "host"), ("country", "country"),
                                                            ("lang", "lang")), required=frozenset({"host"})),
    "paylocity": SearchRule(("_paylocity",), text="url", fields=(("url", "url"),), required=frozenset({"url"})),
    "google_careers": SearchRule(("_google_careers",), text="words", fields=(("location", "words"),),
                                 required=frozenset({"location"}), hosts=("www.google.com",)),
    # the browser's (BROWSER_SEARCHES): server.py's search_company_jobs runs them
    "sitecore": SearchRule(("sitecore_page_url", "sitecore_search"), fields=(("url", "query_url"), ("api", "path")),
                           required=frozenset({"url"})),
    "paycom": SearchRule(("paycom_page_url", "paycom_search", "parse_paycom"), text="segment",
                         hosts=("www.paycomonline.net",)),
    "ukg": SearchRule(("ukg_board_url", "ukg_search"), text="url"),
    "rmk": SearchRule(("rmk_search",), text="url", fields=(("url", "url"),), required=frozenset({"url"})),
    "sfclassic": SearchRule(("sfclassic_page_url", "sfclassic_posting_url", "parse_sfclassic", "sfclassic_search"),
                            fields=(("site", "url"), ("company", "segment")), required=frozenset({"site", "company"})),
    "infor": SearchRule(("infor_search",), fields=(("url", "url"),), required=frozenset({"url"})),
}


def _retry_after(r: httpx.Response) -> float | None:
    """The wait a 429 or 503 asks for in its Retry-After, if it names one."""
    return retry_after_seconds(r.headers.get("Retry-After", ""))


def retry_after_seconds(value: str) -> float | None:
    """The seconds a Retry-After names (seconds, or an HTTP date), if it names a time."""
    value = value.strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        return max(0.0, seconds) if math.isfinite(seconds) else None
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


# An hourly employer's requests are paced: set inside its own task, so only its searches wait (an ordinary employer
# on the same site is searched as it always was: Onto Innovation's is on the host TJX's is). The sites paced are kept
# for the whole process (host -> when its last request started), so a second search of an hourly employer and the
# postings read after a search (recommend) keep the one pace.
PACED: contextvars.ContextVar[bool] = contextvars.ContextVar("paced", default=False)
SITES_KEPT = 3600.0  # a site not asked for this long (seconds) is forgotten: it needs no wait
_SITES: dict[str, float] = {}
_WAITING: dict[str, int] = {}  # host -> the requests waiting their turn now
# The one search by place of an hourly employer (its own task's): the searcher reads more pages, a Workday or an
# Oracle site with no filter for the place says so (NoPlaceFilter), and each opening read is also put in _SO_FAR, so
# a search stopped for time keeps what it had read (one search is one call: stopped, its own list is lost).
_ONCE: contextvars.ContextVar[bool] = contextvars.ContextVar("once", default=False)
_SO_FAR: contextvars.ContextVar[list[Listing] | None] = contextvars.ContextVar("so_far", default=None)


def _site(url: str) -> str:
    """The host an address is on, lower case, "" where it names none (never an error: a posting's address is read as
    it was written, a space or a line's end around it)."""
    try:
        return urlsplit(str(url).strip()).hostname or ""
    except ValueError:
        return ""


def paced_site(url: str) -> None:
    """Count the site an address is on as paced, with no request made to it and no wait for its next one: an hourly
    employer's answer came from the keep (_Keep), and the postings read there after it keep the site's pace."""
    host = _site(url)
    if host:
        _SITES.setdefault(host, _now() - SITE_PAUSE)


_WORKDAY_HOST = re.compile(r"(?:[a-z0-9-]+\.(wd\d+)\.myworkdayjobs|(wd\d+)\.myworkdaysite)\.com", re.I)
# A Workday data centre ("wd1.myworkdayjobs.com": every tenant's host on it) limits a caller's requests across its
# employers (the live check of Dec 17: the first 39 requests answered, then 759 of 1,283 refused with a 429, 592 of
# them on wd1). One that has answered 429 rests (no request to it starts until _RESTS says), and from then on its
# requests start WORKDAY_PAUSE apart, in the order they came; one that never refused is asked as it always was.
_RESTS: dict[str, float] = {}  # data centre -> the time before which no request to it starts
_STRIKES: dict[str, int] = {}  # data centre -> the times running it refused again soon after a rest
_LIMITED: dict[str, float] = {}  # data centre -> when it last answered 429 (paced from then; forgotten as _SITES is)
_CENTRE_LAST: dict[str, float] = {}  # data centre -> when its last request started
# (the turns of a data centre's requests, a lock of its own for each event loop: asyncio's lock wakes its waiters in
# the order they came, and one stopped while it waited, a search out of time, simply leaves the line)
_CENTRE_TURNS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = \
    weakref.WeakKeyDictionary()
_CENTRE_SLOTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]] = \
    weakref.WeakKeyDictionary()


_CENTRE_SENT: dict[str, float] = {}  # data centre -> when a request with its place in hand last went, or will


@contextlib.asynccontextmanager
async def centre_place(url: str) -> AsyncIterator[bool]:
    """A request's turn at its Workday data centre (centre_turn), then its place among those in flight: True with both
    in hand, False where the centre rests too long to wait for (nothing is to be sent). In that order, so none stands
    through a rest holding a place the others would wait for. Both waits are left out of an employer's time (_WAITED). A
    rest begun while it waited its place is waited out too, its place given up,
    and requests let go together still start WORKDAY_PAUSE apart. True at once for any other address."""
    centre = workday_centre(_site(url))
    if not centre:
        yield True
        return
    while await _centre_turn(centre):
        async with in_flight(url):
            if centre in _LIMITED:
                now = _now()
                start = _CENTRE_SENT[centre] = max(now, _CENTRE_SENT.get(centre, now - WORKDAY_PAUSE) + WORKDAY_PAUSE)
                if start > now:
                    await asyncio.sleep(start - now)
                if _RESTS.get(centre, 0.0) > _now():
                    continue
            yield True
            return
    yield False


@contextlib.asynccontextmanager
async def in_flight(url: str) -> AsyncIterator[None]:
    """One of the WORKDAY_AT_ONCE requests a Workday data centre is sent at once, held while this one is out; no wait
    for any other address. The wait for a place is no part of the employer's time (_WAITED), as one for a turn isn't."""
    centre = workday_centre(_site(url))
    if not centre:
        yield
        return
    slots = _CENTRE_SLOTS.setdefault(asyncio.get_running_loop(), {})
    slot = slots.setdefault(centre, asyncio.Semaphore(WORKDAY_AT_ONCE))
    with _standing():
        await slot.acquire()
    try:
        yield
    finally:
        slot.release()


# The seconds the running employer's search has waited on a data centre's turn, rest or place (set by _within for its
# task): left out of the employer's time, so a wait for the other employers there doesn't end its search
_WAITED: contextvars.ContextVar[list[float] | None] = contextvars.ContextVar("waited", default=None)


@contextlib.contextmanager
def _standing() -> Iterator[None]:
    """The time any of the running employer's requests stands within it, counted in _WAITED, once: several at once
    aren't summed."""
    waited = _WAITED.get()
    if waited is None:
        yield
        return
    if not waited[2]:
        waited[1] = _now()  # (waiting since then: _within counts a wait still going on)
    waited[2] += 1
    try:
        yield
    finally:
        waited[2] -= 1
        if not waited[2]:
            waited[0] += max(0.0, _now() - waited[1])
            waited[1] = -1.0


def workday_centre(host: str) -> str:
    """The data centre a Workday host is on ("wd1.myworkdayjobs.com" for a tenant's `<tenant>.wd1.myworkdayjobs.com`,
    "wd5.myworkdaysite.com" for that host), "" for any other: exactly those shapes, never a look-alike (a longer
    host, a port or login in the name)."""
    m = _WORKDAY_HOST.fullmatch(host)
    if not m:
        return ""
    return f"{m.group(1).lower()}.myworkdayjobs.com" if m.group(1) else f"{m.group(2).lower()}.myworkdaysite.com"


def rest_workday(url: str, asked: float | None = None) -> None:
    """The data centre of an address answered 429: no request to it starts for the time it asked (its Retry-After,
    a second at least and WORKDAY_REST_MOST at most), or WORKDAY_REST where it named none, and its requests are
    paced from now on. A second 429 never shortens a rest; one that comes soon after a rest ended (WORKDAY_AGAIN)
    doubles the next (the requests a first refusal caught in flight, refused while it rests, don't count). Any other
    address rests nothing."""
    if centre := workday_centre(_site(url)):
        now = _now()
        ended = _RESTS.get(centre)
        if ended is None or now - ended > WORKDAY_AGAIN:
            _STRIKES.pop(centre, None)  # (its first refusal, or the first in a while)
        elif now >= ended:  # (refused again soon after a rest: not one of the requests the first refusal caught)
            _STRIKES[centre] = _STRIKES.get(centre, 0) + 1
        seconds = min(WORKDAY_REST * 2 ** _STRIKES.get(centre, 0) if asked is None else max(asked, 1.0),
                      WORKDAY_REST_MOST)
        _RESTS[centre] = max(_RESTS.get(centre, 0.0), now + seconds)
        _LIMITED[centre] = now


def resting_long(url: str) -> float | None:
    """The seconds a Workday data centre's rest has left, where that is more than a request waits (WORKDAY_WAIT_MOST):
    the request then ends as refused without being sent. None for any other address, or a rest short enough."""
    centre = workday_centre(_site(url))
    left = _RESTS.get(centre, 0.0) - _now() if centre else 0.0
    return left if left > WORKDAY_WAIT_MOST else None


async def _centre_turn(centre: str) -> bool:
    """Wait for a request's turn at a Workday data centre that has answered 429: after its rest, and WORKDAY_PAUSE
    after the request before it started; no wait at one that never has. False, with no turn taken, where the rest
    has longer left than a request waits (WORKDAY_WAIT_MOST): its caller ends the request, unsent."""
    now = _now()
    for kept in (_LIMITED, _CENTRE_LAST, _CENTRE_SENT):
        for old in [c for c, t in kept.items() if now - t > SITES_KEPT]:
            del kept[old]
    for old in [c for c, t in _RESTS.items() if t < now and c not in _LIMITED]:
        del _RESTS[old]
    if centre not in _LIMITED:
        return True
    turns = _CENTRE_TURNS.setdefault(asyncio.get_running_loop(), {})
    with _standing():
        async with turns.setdefault(centre, asyncio.Lock()):
            while True:
                rest, now = _RESTS.get(centre, 0.0), _now()
                start = max(rest, _CENTRE_LAST.get(centre, now - WORKDAY_PAUSE) + WORKDAY_PAUSE)
                if rest - now > WORKDAY_WAIT_MOST:
                    return False
                if start > now:
                    await asyncio.sleep(start - now)
                if _RESTS.get(centre, 0.0) <= rest:  # (a longer rest begun meanwhile is waited out too)
                    break
            _CENTRE_LAST[centre] = _now()
            return True


async def centre_turn(url: str) -> bool:
    """A request's turn at its Workday data centre (_centre_turn: False where it rests too long to wait for), True
    with no wait for any other address."""
    centre = workday_centre(_site(url))
    return await _centre_turn(centre) if centre else True


async def pace(url: str, by_site: bool | None = None, centre: bool = True) -> bool:
    """Wait, for a request to a paced site (from a paced employer's task, or to a site already paced), until
    SITE_PAUSE has passed since the last request to it started, then count this one as started: True. False, and no
    wait for the site, for any other. The next start is taken in one step, with no wait between reading and writing,
    so any number of tasks queue in order. A turn taken by a request that was stopped while it waited (a search out
    of time, Stop search) is given back once none is waiting: the next request waits one pause at most.
    A request to a Workday data centre that has answered 429 (any employer's) then waits for that data centre's turn
    (_centre_turn), after its own site's: the two are separate lines, so an hourly employer's two seconds never hold
    the data centre's other employers. `by_site`: whether the host's own pace applies (True from a paced employer's
    request, False from any other's); None reads it from the task and the sites paced. `centre` False: the site's
    own pace alone."""
    host = _site(url)
    by_host = bool(host) and ((PACED.get() or host in _SITES) if by_site is None else by_site)
    if by_host:
        now = _now()
        for old in [h for h, t in _SITES.items() if now - t > SITES_KEPT]:
            del _SITES[old]
        last = _SITES.get(host)
        if last is not None and not _WAITING.get(host):
            last = min(last, now)  # (a start still ahead that no request waits for was given up)
        start = now if last is None else max(now, last + SITE_PAUSE)  # (the first request to a site waits for none)
        _SITES[host] = start
        if (wait := start - now) > 0:
            _WAITING[host] = _WAITING.get(host, 0) + 1
            try:
                await asyncio.sleep(wait)
            finally:
                _WAITING[host] -= 1
                if not _WAITING[host]:
                    del _WAITING[host]
    if centre:  # (a posting's read, and _send, take that turn themselves, to learn whether it was taken)
        await centre_turn(url)
    return by_host


async def _send(client: httpx.AsyncClient, method: str, url: str, **kw: Any) -> httpx.Response:
    """The request, tried up to three times (a connection that fails, twice) while the site reports a passing problem
    (Workday answers the odd search with a 502), after the wait the site asks for when it
    names one (a 429's Retry-After); one that asks for longer than a search waits is its answer."""
    tries = 1 if ONE_TRY.get() else 3
    for attempt in range(tries):
        wait = RETRY_DELAY * 2 ** attempt
        # (a paced employer's own request, and any employer's to a Workday data centre: an ordinary employer's to
        # another site is sent as it always was; a single try, Add an employer's, waits for nothing)
        paced = PACED.get() or (not ONE_TRY.get() and bool(workday_centre(_site(url))))

        def rested() -> httpx.Response:
            # (the data centre asked to be left longer than a search waits: its answer, with nothing sent)
            left = resting_long(url) or WORKDAY_WAIT_MOST
            return httpx.Response(429, headers={"Retry-After": str(math.ceil(left))},
                                  request=client.build_request(method, url, **kw))

        if paced:
            if resting_long(url) is not None:
                return rested()
            await pace(url, PACED.get(), centre=False)
        try:
            async with centre_place(url) if paced else in_flight(url) as may_go:
                if may_go is False:  # (a long rest begun while this one waited)
                    return rested()
                r = await client.request(method, url, **kw)
        except httpx.TransportError as e:
            unreached = isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
            if attempt == tries - 1 or unreached and attempt >= CONNECT_TRIES - 1:
                raise
        else:
            _heard()
            asked = _retry_after(r) if r.status_code in RETRY_STATUS else None
            if r.status_code == 429:  # (a data centre asked to be left alone: no request to it starts till then)
                rest_workday(url, asked)
            if r.status_code not in RETRY_STATUS or attempt == tries - 1:
                return r
            if asked is not None and asked > RETRY_AFTER_MOST:
                return r
            wait = wait if asked is None else asked
        await asyncio.sleep(wait)
    raise AssertionError("unreachable")


# Where a site sends every request while it's down: Workday's community.workday.com/maintenance-page
# and www.myworkday.com/wday/drs/outage (its weekend maintenance, live, Oct 2026). The page's own
# name, on another host: never a posting's address ("/job/Maintenance-Technician") or a search
# for maintenance work on the site itself
_DOWN = re.compile(r"maintenance(?:-page)?|outage", re.I)
# ... or a host of its own named for it: jobs.sprouts.com sent every search to outage.sprouts.com/sproutsdotcom/ (the
# live check, Nov 2026), and the page there was read as "JSONDecodeError: Expecting value"
_DOWN_HOSTS = ("outage", "maintenance")


def _raise_for(r: httpx.Response, url: str) -> None:
    asked = httpx.URL(url).host
    if r.history and r.url.host != asked and (_DOWN.fullmatch(r.url.path.rstrip("/").rsplit("/", 1)[-1])
                                              or r.url.host.split(".")[0].lower() in _DOWN_HOSTS):
        raise SearchError(f"{asked} is down for maintenance (it sends searches to "
                          f"{r.url.host}{r.url.path}); try again in a few hours")
    if ONE_TRY.get() and r.headers.get("cf-mitigated"):  # (Add an employer's search: a challenge, whatever its status)
        raise SearchError(f"{asked} turned the search away (a challenge page)", status=403)
    if r.status_code >= 400:
        wait = _retry_after(r) if r.status_code in RETRY_STATUS else None
        raise SearchError(f"HTTP {r.status_code} from {url.split('?')[0]}"
                          + (f" (it asks to be left {round(wait)} s before the next try)" if wait else ""),
                          status=r.status_code)


def _json(r: httpx.Response, url: str) -> Any:
    """A search's answer read as JSON, which every search reads its answer through. One that isn't (Workday's weekend
    maintenance, the live check's run 125, Oct 17: every search answered at its own address, with no redirect, by an
    empty or HTML page) is said as the site not giving its job list, not as a JSONDecodeError."""
    try:
        return r.json()
    except ValueError:
        kind = (r.headers.get("content-type") or "").split(";")[0].strip() or "nothing"
        raise SearchError(f"{httpx.URL(url).host} answered its job search with a page, not its list (HTTP "
                          f"{r.status_code}, {kind}): most likely down for maintenance; "
                          "try again in a few hours") from None


# --------------------------------------------------------------------- entry point


@dataclass
class Watch:
    """What watches a search while it runs (recommend's, for the desk): server.search_company_jobs reads it from the
    task (watched), so a search run any other way is unchanged."""
    expect: Callable[[dict[str, set[str]]], None]  # the employers that will be searched: name -> their shared_hosts
    found: Callable[[str, list[dict[str, Any]], str], None]  # an employer's answer: name, its kept rows, its error
    busy: Callable[[], bool] | None = None  # is a job queued or being filled? (the browser searches then take one tab)
    rank: Callable[[str], int] | None = None  # which employers are asked first (lower first), by name
    # the employers whose site refused this search (named before their answer is told): none of their postings are read
    refused: set[str] = field(default_factory=set)


WATCH: contextvars.ContextVar[Watch | None] = contextvars.ContextVar("watch", default=None)


@contextlib.contextmanager
def watched(watch: Watch) -> Iterator[None]:
    """Searches started within it, in this task and its own, are watched by `watch`."""
    token = WATCH.set(watch)
    try:
        yield
    finally:
        WATCH.reset(token)


_PACED_TOGETHER = frozenset({"www.governmentjobs.com"})  # hosts many employers are on, their requests paced together


def shared_host(url: str) -> str:
    """The host an address shares with other employers' searches and postings: a Workday data centre or NEOGOV's one
    host; "" for any other."""
    host = _site(url)
    return workday_centre(host) or (host if host in _PACED_TOGETHER else "")


def _shared_hosts(company: dict[str, Any]) -> set[str]:
    """The shared hosts an employer's search asks (shared_host), from its entry."""
    search = company.get("search") or {}
    if "neogov" in search:
        return set(_PACED_TOGETHER)
    sites = search.get("workday") or []
    return {shared_host(str(u)) for u in (sites if isinstance(sites, list) else [sites])} - {""}


def _search_kinds(company: dict[str, Any]) -> tuple[str | None, str | None]:
    """An employer's kind of search over HTTP, and in the browser: one of the two, or neither."""
    search = company.get("search") or {}
    kind = next((k for k in SEARCHERS if k in search), None)
    return kind, None if kind else next((k for k in BROWSER_SEARCHES if k in search), None)


_COMPANY_WORDS = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "llc", "plc", "the", "group",
                  "holdings", "technologies", "technology", "international", "usa", "us", "america", "americas",
                  "north", "arizona", "az", "careers", "jobs"}


def _pick(companies: list[dict[str, Any]], names: list[str] | None) -> list[dict[str, Any]]:
    if not names:
        return companies
    wanted = [norm(n) for n in names]

    def named(w: str, name: str) -> bool:
        # whole words ("TEL" isn't in "Intel", nor "ASM" in "ASML"), or the start of the name, when that's more than a
        # short code: "Applied Material", "Micro"; or the name inside what was asked for when the rest only says what
        # kind of company it is ("Intel Corporation"), not when it names another ("Maricopa County Community College
        # District" isn't Maricopa County)
        if within_words(w, name) or len(w) >= 5 and name.startswith(w):
            return True
        return within_words(name, w) and set(w.split()) - set(name.split()) <= _COMPANY_WORDS

    return [c for c in companies if any(named(w, norm(c["name"])) for w in wanted)]


def _title_rank_of(matched: Callable[[str], bool], near_titles: Collection[str]) -> Callable[[Listing], int]:
    """How an opening's title ranks among those kept: 0 one of the titles, 1 near one of the person's own, 2 other."""
    from .recommend import _near_target

    mine = list(near_titles)
    return lambda x: 0 if matched(x.title) else 1 if mine and _near_target(x.title, mine) else 2


def keep_listings(company: str, listings: list[Listing], terms: list[str], limit: int,
                  query: str = "", posted_within_days: int | None = None,
                  matches: Callable[[str], bool] | None = None,
                  near_titles: Collection[str] = ()) -> list[dict[str, Any]]:
    """Deduplicate, apply the location filter, note broad locations, put listings whose
    title matches the query first (others matched on description), cap at `limit`.
    `matches`: what a title matching the query is here, in place of title_in_query (every title of the query, each
    as title_matches reads it): search_companies passes the same with the kinds' titles read strictly.
    `posted_within_days`: leave out those posted longer ago; one whose date isn't given (seven systems give none) or
    can't be read stays (a fact the list doesn't give never hides a job). `near_titles` (the person's own): after the
    titles that match, those near one of them come before the rest (recommend._near_target)."""
    from .recommend import days_since  # (recommend reads the search's results: imported here, not at the top)

    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    # (ALL the query's titles, as scoring counts them: the searches sent are limited to MAX_ALTERNATIVES, and a
    # whole-board reader still keeps by the first four itself: _greenhouse, _lever, _titled and the like)
    matched = matches or (lambda title: title_in_query(title, query))
    if query:
        rank = _title_rank_of(matched, near_titles)
        listings = sorted(listings, key=rank)
    for listing in listings:
        if listing.url in seen:
            continue
        seen.add(listing.url)
        if posted_within_days is not None and (days := days_since(listing.posted)) is not None \
                and days > posted_within_days:
            continue
        listing.company = company
        if not listing.workplace:  # ("Remote - US"; "Phoenix, AZ; Remote", "Remote options (Arizona)": an option)
            for k, v in wplace.fields(*wplace.location_said(listing.location), source="location").items():
                setattr(listing, k, v)
        where = location_matches(listing.location, terms)
        if where is False and listing.in_area:
            where = True  # (the site's own area filter found it: in the area, however the site names its place)
        if where is False:
            continue
        if where is None:
            listing.notes.append(f"location given as {listing.location!r}; check the posting" if listing.location
                                 else "no location given; check the posting")
        row = listing.to_dict()
        if query:
            row["title_match"] = matched(listing.title)
        kept.append(row)
        if len(kept) >= limit:
            break
    return kept


async def search_companies(
    query: str,
    names: list[str] | None = None,
    location: str | None = None,
    limit: int = 20,
    client: httpx.AsyncClient | None = None,
    companies: list[dict[str, Any]] | None = None,
    posted_within_days: int | None = None,
    strict_titles: Collection[str] = (),
    near: Place | None = None,
    *,
    fresh: bool = False,
    reach: Reach | None = None,
    on_found: Callable[[str, list[dict[str, Any]], str], None] | None = None,
    on_start: Callable[[dict[str, set[str]], list[dict[str, Any]]], None] | None = None,
    on_refused: Callable[[str], None] | None = None,
    rank: Callable[[str], int] | None = None,
    within: float | None = None,
) -> dict[str, Any]:
    """`reach`: the caller's record of which sites answered, to be said by it (Reach.say) once its own browser
    searches are done; without one, it's said here.
    `on_found`: called with an employer's name, its kept rows and its error ("" for none) as each one searched over
    HTTP answers, or at the end where it wasn't asked (Reach.given_up). `on_refused`: called with the name of one whose
    site refused (REFUSED, or a bot check), before that.
    `on_start`: called before the first request with the employers that will be searched (name ->
    shared_hosts) and those only the browser can search (needs_browser, returned as ever). `rank`: the employers
    started first, lower first (the results are the same whatever the order).
    `fresh`: ask every site again (an hourly employer's answer by place is otherwise kept a few hours: _Keep;
    never with JOB_APPLY_NEVER_SUBMIT=1, the live check's).
    `near` (the person's home town): an hourly employer's openings are kept nearest it first (_each_title_in_turn).
    `within` (miles; else within_distance's): with `near` in the place searched, a site that can be asked by distance
    is (an Oracle one).
    `strict_titles` (casefolded): the query's titles the desk added for the kinds of hourly work the person chose
    (config.kind_titles), which an hourly employer's openings are kept by only where the opening is that job, as
    scoring counts them (title_in_query)."""
    from .recommend import days_since  # (as in keep_listings)
    companies = _pick(companies if companies is not None else load_companies(), names)
    terms = location_terms(location)
    own = client is None
    client = client or _plain_client()
    results: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    none_kept: dict[str, int] = {}  # (employers that kept no opening, and what their site said it has in the area)
    browser_only: list[dict[str, str]] = []
    needs_browser: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(EMPLOYERS_AT_ONCE)
    keep = _Keep(fresh or config.never_submit())
    whose = reach or Reach()
    facts = None if fresh or config.never_submit() else _Facts()
    miles = within or _WITHIN.get()
    town = near if near and location_matches(near.label, terms) is True else None
    around = (town, miles) if town and miles else None

    searched: list[dict[str, Any]] = []
    expected: dict[str, set[str]] = {}
    for company in companies:  # (all of them first: a system's count, Reach's, is of every employer asked)
        kind, browser_kind = _search_kinds(company)
        if kind is None and browser_kind is None:
            browser_only.append({"company": company["name"], "careers_url": company.get("careers_url", "")})
            continue
        asks = kind or str(browser_kind)
        whose.add(company["name"], asks, company["search"][asks])
        expected[company["name"]] = _shared_hosts(company)
        if browser_kind:
            needs_browser.append({"company": company["name"], "kind": browser_kind,
                                  "config": company["search"][browser_kind]})
        else:
            searched.append(company)
    if rank is not None:
        searched.sort(key=lambda c: rank(c["name"]))

    async def one(company: dict[str, Any]) -> None:
        search = company["search"]
        kind = str(_search_kinds(company)[0])
        fetch = max(limit, FETCH_WHEN_FILTERING) if terms or posted_within_days is not None else limit
        found: list[Listing] = []
        once = by_place(company, kind, terms, around is not None)  # (once, by place, with no title)
        hourly = once  # (... paced, timed and kept as an hourly employer's)
        asked = site_alternatives(search[kind], query)
        by_home = False  # (some read around the home town, the rest by title: put in one order after)
        so_far: list[Listing] = []
        kept_key = ""
        if hourly:
            at = (around[0].label, around[1]) if around and kind == "oracle" else None
            kept_key = _Keep.key(kind, search[kind], terms if at is None else [*terms, f"{at[0]} {at[1]:g}"])
        kept = keep.get(kept_key) if hourly else None  # (the keep: no request, no wait, no time of the cap)
        if kept is None:
            _FACTS.set(facts)
            _NEAR.set(around)
            _HOME.set(town if hourly else None)
            if once:
                _ONCE.set(True)
                _SO_FAR.set(so_far)
            if hourly:
                PACED.set(True)  # (this employer's own task: only its requests are paced)
        wordings = [""] if once else wordings_for(kind, asked)
        matches = (lambda title: title_in_query(title, query, strict_titles)) if query.strip() else None
        cap = kept_limit(company, limit)
        rank = _title_rank_of(matches or (lambda title: True),
                              [t for t in all_alternatives(query) if t.casefold() not in strict_titles]
                              if not is_hourly(company) else [])
        _WANTED.set((None, lambda x: 0 if rank(x) == 0 else None) if hourly else (cap, rank))
        notes: dict[str, Any] = {"titles": len(wordings)}
        _NOTES.set(notes)
        _TITLE_FIRST.set(bool(terms) and not is_hourly(company) and not ONE_TRY.get())
        counted: list[int] = []
        _COUNTED.set(counted)
        failed: list[str] = []
        unreached: list[str] = []  # (the hosts of the failures that were no answer at all)
        heard: list[bool] = []  # (a response that came back, whatever it said)
        refused: list[bool] = []
        tried = total = 0

        def came_back() -> None:
            heard.append(True)
            whose.came_back(company["name"])

        async def in_turn() -> None:
            nonlocal tried, once, hourly, wordings, by_home
            nonlocal total
            todo = list(wordings)
            total = len(todo)
            while todo:
                wording = todo.pop(0)
                tried += 1
                notes["rows"] = []  # (what this wording reads: kept where it then fails part way)
                notes["more"] = bool(todo)  # (another is asked after it)
                try:
                    found.extend(await SEARCHERS[kind](client, search[kind], wording,
                                                       max(limit, HOURLY_FETCH) if once else fetch, terms))
                except NoPlaceFilter:  # the site can't be asked for the place: by title, as any other (still paced)
                    once, hourly, wordings, tried = False, False, wordings_for(kind, asked), 0
                    todo = list(wordings)
                    total = notes["titles"] = len(todo)
                    _ONCE.set(False)
                    area = [x for x in so_far if x.in_area or location_matches(x.location, terms) is not False]
                    so_far.clear()
                    by_home = bool(area) and kind == "oracle"
                    if by_home:  # (what was read by place, nearest home first: enough is enough)
                        near_home = _each_title_in_turn(area, query, strict_titles, _miles_from(near, terms)) \
                            if query.strip() else area
                        found.extend(near_home)
                        # (counted as they will be kept: none of the next state's, nor posted too long ago)
                        if len({x.url for x in near_home if posted_within_days is None or (
                                days_since(x.posted) or 0) <= posted_within_days}) >= max(cap, HOURLY_KEEP):
                            # (of an area read in part, the titles none of these is one of are asked for still)
                            todo = [w for w in todo if notes.get("newest") and not any(
                                target_hit(x.title, [w], strict_titles) for x in near_home)]
                            tried, total = (0, len(todo)) if todo else (1, 1)
                            notes["titles"] = total
                # no site there to answer: nor for its next wordings
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    failed.append(f"{type(e).__name__}: {str(e)[:200]}")
                    host = ""
                    with contextlib.suppress(RuntimeError):  # (an error raised with no request: no host to name)
                        host = e.request.url.host
                    unreached.append(host or urlsplit(company.get("careers_url") or "").hostname or "")
                    found.extend(notes["rows"])
                    return
                except Exception as e:  # an odd response must not sink the other searches
                    failed.append(f"{type(e).__name__}: {str(e)[:200]}")
                    found.extend(notes["rows"])
                    if getattr(e, "status", None) in REFUSED:  # (refused: never asked again this search)
                        refused.append(True)
                        return
                if said := notes.get("refused"):  # (what it gave is in `found`: the refusal is said all the same)
                    failed.append(said)
                    refused.append(True)
                    return

        seconds = HOURLY_SECONDS if hourly else EMPLOYER_SECONDS
        if kept is not None:
            found, tried, total, in_time = kept, len(wordings), len(wordings), True
            for site in {_site(x.url) for x in kept}:  # (its postings are read after: in turn, as after a search)
                paced_site(f"https://{site}/")
        else:
            async with sem, whose.turn(company["name"], WORKDAY_AT_ONCE):
                if whose.given_up(company["name"]):
                    return
                _HEARD.set(came_back)
                in_time = await _within(in_turn(), seconds)
            # a whole answer by place, before the titles are applied (an employer with several sites keeps none:
            # one site down and the other answering reads as no failure, _workday)
            if (hourly and in_time and (not failed or notes.get("listed")) and tried == total
                    and not isinstance(search[kind], list)):
                keep.put(kept_key, found)
        # (a kind's title read strictly wherever the employer is searched: "Server" never puts a "Windows Server
        # Administrator" among the forty kept)
        if not once and not in_time:
            found.extend(notes.get("rows") or [])  # (... and what the wording stopped had read)
        if once:
            if (failed or not in_time) and not found:
                found = list(so_far)  # (what the one search had read when it failed or was stopped)
            if query.strip() and is_hourly(company):
                found = _each_title_in_turn(found, query, strict_titles, _miles_from(near, terms))
        elif by_home and query.strip():  # (each title in turn, nearest first; then the near titles their search gave)
            ranked = _each_title_in_turn(found, query, strict_titles, _miles_from(near, terms))
            titled = {id(x) for x in ranked}
            found = ranked + [x for x in found if id(x) not in titled]
        if not in_time:
            errors[company["name"]] = (f"its searches took over {seconds} s, so they were stopped"
                                       + ("; the results found by then are listed" if found else ""))
        elif tried < total:  # (a site that stopped answering, or refused)
            untried = total - tried
            said = "the site refused" if refused else "the site didn't answer"
            errors[company["name"]] = (f"{failed[-1]} ({said}, so its other {untried} "
                                       + ("searches weren't" if untried > 1 else "search wasn't") + " tried"
                                       + ("; the earlier ones' results are listed)" if found else ")"))
        elif failed:
            partial = len(failed) < total
            errors[company["name"]] = failed[0] + (
                f" ({len(failed)} of {total} searches failed; the others' results are listed)"
                if partial else " (part way: the results it gave by then are listed)" if found else "")
        if kept is None:  # (with no wait since its turn ended, so those waiting for one see this first)
            # (never a resting data centre's refusal, made up here without asking: neither way)
            if unreached and not found and len(unreached) == len(failed):
                whose.note(company["name"], unreached[0])
                errors[company["name"]] = unanswered(unreached[0])
            elif heard or found or in_time and not failed:
                whose.note(company["name"], None)
        rows = keep_listings(company["name"], found, terms, cap, query, posted_within_days, matches,
                             () if is_hourly(company) else
                             [t for t in all_alternatives(query) if t.casefold() not in strict_titles])
        if not rows and counted and company["name"] not in errors:
            none_kept[company["name"]] = max(counted)
        results.extend(rows)
        if refused and on_refused is not None:
            on_refused(company["name"])
        if on_found is not None:
            on_found(company["name"], rows, errors.get(company["name"], ""))

    if on_start is not None:
        on_start(expected, needs_browser)
    places_read = _PLACES_READ.set({})  # (the employers' tasks share it: each posting is read once a run)
    try:
        await asyncio.gather(*(one(c) for c in searched))
        await asyncio.gather(*(one(c) for c in searched if whose.ask_after_all(c["name"])))
        if on_found is not None:
            for company in searched:
                if company["name"] in whose.skipped:
                    on_found(company["name"], [], whose.not_asked(company["name"]))
    finally:
        _PLACES_READ.reset(places_read)
        if own:
            await client.aclose()
    if reach is None:
        whose.say(errors)
    results.sort(key=lambda r: (r["company"], not r.get("title_match", True), r["title"]))
    return {"results": results, "errors": errors, "browser_only": browser_only, "needs_browser": needs_browser,
            "asked": len(companies) - len(browser_only),  # (how many were searched: all in errors, none answered)
            **({"none_kept": none_kept} if none_kept else {})}

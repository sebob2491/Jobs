"""Add an employer to Find jobs by pasting a link to its careers page or one of its jobs.

The link is untrusted input. The desk never fetches it. It works out which job system the link is on and, from the
link's words alone, the search Find jobs would make there (derive); tries that search once with the person's job titles
(try_search: one request each, never retried, never around a site's checks); and writes the employer into the person's
own employer list (add). The only requests made are the ones search.py's readers make, to addresses built from the
derived search, on the job system's own domains (_guard refuses anything else, redirects included).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from . import config, search
from .ats import _ORACLE_HOST, COMPANY_HOSTS, detect_ats, workday_parts
from .autofill import norm
from .postings import USER_AGENT
from .systems import own_host

MAX_OWN = 100  # employers in a person's own list
LINK_MOST = 2000
SEARCH_SECONDS = 60
FOUND_MOST = 50

# The words the page says (each in this one place)
MESSAGES = {
    "not_https": "That isn't a link the desk can use. Paste one that starts with https://",
    "not_a_link": "That isn't a link to an employer's site. Paste the address of its careers page or one of its jobs.",
    "own_site": "I can't search {host} from here: it's the employer's own careers site. You can still paste job links "
                "from it under Add job links, and each is filled as usual.",
    "no_search": "I can't search this employer's site from here yet. You can still paste job links from it under Add "
                 "job links, and each is filled as usual.",
    "turned_away": "{employer}'s site turned the search away, so the desk stopped there. It never gets around a "
                   "site's checks. You can still paste job links from it under Add job links.",
    "no_answer": "{employer}'s site didn't answer the search, so nothing was added. Try again later, or paste job "
                 "links from it under Add job links.",
    "unconfirmed": "I couldn't confirm a search on {employer}'s site, so nothing was added. You can still paste job "
                   "links from it under Add job links.",
    "already": "{employer} is already searched: it's on {label}.",
    "too_many": f"You've added {MAX_OWN} employers. Remove one before adding another.",
    "unchangeable": "Your employer list is written in a way the desk can't change, so nothing was added.",
    "unwritable": "The desk couldn't save your employer list, so nothing was added.",
    "remove_unchangeable": "The desk couldn't take {name} out of your list: your companies file is written in a way it "
                           "can't change safely. Open the folder and remove its line by hand.",
    "bad_name": "Type the employer's name as you'd say it, such as Axon: 2 to 80 letters, "
                "with no < > or curly brackets.",
}
# whether the words say job links can still be pasted
PASTE = {"own_site", "no_search", "turned_away", "no_answer", "unconfirmed"}
FOUND_MANY = "Found {n} openings at {employer} for your job titles. Find jobs searches it from now on."
FOUND_MOST_WORDS = "Found {n} or more openings at {employer} for your job titles. Find jobs searches it from now on."
FOUND_ONE = "Found 1 opening at {employer} for your job titles. Find jobs searches it from now on."
FOUND_NONE = "Found no openings at {employer} for your job titles today. Find jobs searches it from now on."
NOT_TRIED = ("Added {employer}. Its site is searched in the desk's own browser, so it wasn't tried here. Find jobs "
             "searches it from now on.")
BY_HAND = "{name} was written into your employer list by hand, so the desk leaves it as it is."
NOT_THERE = "{name} isn't one of the employers you added here."


class CantSearch(ValueError):
    """Why an employer can't be added; the words are the person's. `paste`: whether to say job links can still be
    pasted under Add job links."""

    def __init__(self, why: str, employer: str = "", host: str = "", label: str = "") -> None:
        self.why = why
        self.paste = why in PASTE
        super().__init__(MESSAGES[why].format(employer=employer or "The employer", host=host, label=label)
                         if why in MESSAGES else why)


class OffSite(Exception):
    """A request the desk refused to send: to a host that isn't the job system's, or not over https."""


@dataclass(frozen=True)
class Derived:
    ats: str
    kind: str
    cfg: Any
    careers_url: str
    guessed: bool = False


_HOST_CHARS = re.compile(r"^[a-z0-9.-]{1,253}$")
_TOKEN = re.compile(r"^(?!\.)(?!.*\.\.)[A-Za-z0-9_.-]{1,100}$")  # (never a dot first or two together: "..")
_SR_TOKEN = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_ORACLE_SITE = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
_PORTAL = re.compile(r"^[a-z0-9-]{1,63}$")
_DOMAIN = re.compile(r"^[a-z0-9.-]{3,100}$")
_LOCALE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")
_WD_JOBS_HOST = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.myworkdayjobs\.com$")
_WD_SITE_HOST = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.myworkdaysite\.com$")
_ORACLE_PATH = re.compile(r"^(?:/hcmUI/CandidateExperience)?/[A-Za-z]{2}(?:-[A-Za-z]{2})?/sites/([^/]+)(?:/|$)",
                          re.I)
_ICIMS_HOST = re.compile(r"^([a-z0-9-]+)\.icims\.com$")
GREENHOUSE_BOARDS = ("boards.greenhouse.io", "job-boards.greenhouse.io")


def _parts(link: str) -> tuple[Any, str]:
    """The link's split address and host, after the checks every link gets (a CantSearch otherwise)."""
    link = (link or "").strip()
    if not link or len(link) > LINK_MOST or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in link):
        raise CantSearch("not_a_link")
    try:
        u = urlsplit(link)
        port = u.port
    except ValueError:
        raise CantSearch("not_a_link") from None
    if u.scheme.lower() != "https":
        raise CantSearch("not_https")
    host = (u.hostname or "").lower().rstrip(".")
    if not host or "@" in u.netloc or host == "localhost" or not _HOST_CHARS.match(host) or port not in (None, 443):
        raise CantSearch("not_a_link")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise CantSearch("not_a_link")
    return u, host


def derive(link: str) -> Derived:
    """The search a pasted link gives, from its words alone (a CantSearch, with the reason, when it gives none)."""
    u, host = _parts(link)
    link = link.strip()
    system = detect_ats(link)
    if system == "oracle_hcm" and not _ORACLE_HOST.search(host):
        raise CantSearch("no_search")  # (an employer's own address with an Oracle path: the pod isn't in the link)
    if not own_host(system, host) and not (system == "oracle_hcm" and _ORACLE_HOST.search(host)):
        raise CantSearch("own_site", host=host)
    query = parse_qs(u.query)
    path = [p for p in u.path.split("/") if p]
    if system == "workday":
        return _workday(link, host, path)
    if system == "greenhouse":
        return _greenhouse(host, path, query)
    if system == "lever":
        return _lever(host, path)
    if system == "smartrecruiters":
        return _smartrecruiters(host, path)
    if system == "oracle_hcm":
        return _oracle(host, u.path)
    if system == "icims":
        return _icims(host)
    if system == "eightfold":
        return _eightfold(host, query)
    raise CantSearch("no_search")


def _workday(link: str, host: str, path: list[str]) -> Derived:
    parts = workday_parts(link)
    if not parts or not _TOKEN.match(parts["site"]) or not _TOKEN.match(parts["tenant"]):
        raise CantSearch("no_search")
    if _WD_JOBS_HOST.match(host):
        cfg = f"https://{host}/{parts['site']}"
    elif _WD_SITE_HOST.match(host):
        rest = path[1:] if path and _LOCALE.match(path[0]) else path
        if len(rest) < 3 or rest[0] != "recruiting":
            raise CantSearch("no_search")
        cfg = f"https://{host}/recruiting/{parts['tenant']}/{parts['site']}"
    else:
        raise CantSearch("no_search")
    return Derived("workday", "workday", cfg, cfg)


def _greenhouse(host: str, path: list[str], query: dict[str, list[str]]) -> Derived:
    if host not in GREENHOUSE_BOARDS:
        raise CantSearch("no_search")
    token = (query.get("for") or [""])[0] or (path[0] if path and path[0] != "embed" else "")
    if not _TOKEN.match(token):
        raise CantSearch("no_search")
    return Derived("greenhouse", "greenhouse", token, f"https://job-boards.greenhouse.io/{token}")


def _lever(host: str, path: list[str]) -> Derived:
    if host != "jobs.lever.co" or not path or not _TOKEN.match(path[0]):
        raise CantSearch("no_search")
    return Derived("lever", "lever", path[0], f"https://jobs.lever.co/{path[0]}")


def _smartrecruiters(host: str, path: list[str]) -> Derived:
    if host not in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") or not path:
        raise CantSearch("no_search")
    company = path[0]
    if company == "oneclick-ui":  # (its apply form's address: /oneclick-ui/company/<Company>/...)
        company = path[2] if len(path) > 2 and path[1] == "company" else ""
    if not _SR_TOKEN.match(company):
        raise CantSearch("no_search")
    return Derived("smartrecruiters", "smartrecruiters", company, f"https://jobs.smartrecruiters.com/{company}")


def _oracle(host: str, path: str) -> Derived:
    m = _ORACLE_PATH.match(path)
    if not m or not _ORACLE_SITE.match(m.group(1)):
        raise CantSearch("no_search")
    site = m.group(1)
    return Derived("oracle_hcm", "oracle", {"host": host, "site": site},
                   f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/jobs")


def _icims(host: str) -> Derived:
    m = _ICIMS_HOST.match(host)
    if not m or not _PORTAL.match(m.group(1)):
        raise CantSearch("no_search")
    portal = m.group(1)
    return Derived("icims", "icims", portal, search.icims_page_url(portal, "").split("?")[0] + "?ss=1")


def _eightfold(host: str, query: dict[str, list[str]]) -> Derived:
    bare = host.removeprefix("www.")
    given = (query.get("domain") or [""])[0].lower()
    if given and not (_DOMAIN.match(given) and "." in given):
        raise CantSearch("no_search")
    if bare.endswith(".eightfold.ai"):
        if not given:
            raise CantSearch("no_search")
        return Derived("eightfold", "eightfold", {"host": bare, "domain": given}, f"https://{bare}/careers")
    if COMPANY_HOSTS.get(bare) != "eightfold":
        raise CantSearch("no_search")
    guessed = not given
    domain = given or ".".join(bare.split(".")[-2:])  # (careers.lamresearch.com: lamresearch.com)
    return Derived("eightfold", "eightfold", {"host": bare, "domain": domain}, f"https://{bare}/careers", guessed)


# --------------------------------------------------------------------- the one test search


def _client() -> httpx.AsyncClient:
    """The client the test search sends with (the tests replace it); `add` puts its guard on it."""
    return httpx.AsyncClient(headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
                             follow_redirects=True, timeout=20)


def _guard(d: Derived) -> Callable[[httpx.Request], Awaitable[None]]:
    """A hook refusing every request (redirects too: httpx runs it for each hop) that isn't https, to an address
    by number, off the job system's own domains or, for a search on one tenant's host, anywhere but that host."""
    exact = d.cfg["host"] if isinstance(d.cfg, dict) else httpx.URL(d.cfg).host if d.ats == "workday" else None

    async def guard(request: httpx.Request) -> None:
        url = request.url
        host = url.host.lower().rstrip(".")
        try:
            ipaddress.ip_address(host.strip("[]"))
            raise OffSite(host)
        except ValueError:
            pass
        if url.scheme != "https" or url.port not in (None, 443):
            raise OffSite(host)
        if exact is not None and host != exact:
            raise OffSite(host)
        if exact is None and not own_host(d.ats, host):
            raise OffSite(host)

    return guard


async def try_search(entry: dict[str, Any], titles: list[str], client: httpx.AsyncClient) -> int:
    """One try of the site's own search with these job titles, as Find jobs makes it: how many openings it found
    (50 at most). A site that turns it away (401, 403, 429, a challenge) is a CantSearch("turned_away"); one that
    doesn't answer, or answers oddly, "no_answer". Never retried."""
    name = str(entry.get("name") or "")
    kind = next(k for k in search.SEARCHERS if k in entry["search"])
    cfg = entry["search"][kind]
    query = " | ".join(titles[:search.MAX_ALTERNATIVES])

    async def run() -> list[search.Listing]:
        found: list[search.Listing] = []
        for wording in search.wordings_for(kind, query):
            found += await search.SEARCHERS[kind](client, cfg, wording, FOUND_MOST, [])
        return found

    once = search.ONE_TRY.set(True)
    try:
        found = await asyncio.wait_for(run(), SEARCH_SECONDS)
    except search.SearchError as e:
        raise CantSearch("turned_away" if e.status in (401, 403, 429) else "no_answer", employer=name) from None
    except Exception:  # (a timeout, a refused address, a JSON surprise, a site that isn't there)
        raise CantSearch("no_answer", employer=name) from None
    finally:
        search.ONE_TRY.reset(once)
    return len(search.keep_listings(name, found, [], FOUND_MOST, query))


# --------------------------------------------------------------------- adding


def _folded(name: str) -> str:
    """A name as it may be written: its spaces folded, 2 to 80 characters, no control characters, none of <>{}; ""
    for one that isn't."""
    name = " ".join(str(name or "").split())
    if not 2 <= len(name) <= 80 or any(unicodedata.category(c).startswith("C") for c in name) \
            or any(c in name for c in "<>{}"):
        return ""
    return name


async def _site_name(d: Derived, client: httpx.AsyncClient) -> str:
    """The employer's name where its job system says it (Greenhouse's board, SmartRecruiters' first posting); "" for
    the others, and when it can't be read."""
    if d.ats == "greenhouse":
        url, params = f"https://boards-api.greenhouse.io/v1/boards/{d.cfg}", None
    elif d.ats == "smartrecruiters":
        url, params = f"https://api.smartrecruiters.com/v1/companies/{d.cfg}/postings", {"limit": 1}
    else:
        return ""
    try:
        r = await client.get(url, params=params)
    except Exception:
        return ""
    if r.status_code in (401, 403, 429) or r.headers.get("cf-mitigated"):
        raise CantSearch("turned_away")  # (the site said no: not asked again with a name, to search it once more)
    try:
        data = r.json() if r.status_code == 200 else {}
        if d.ats == "greenhouse":
            return _folded(str(data.get("name") or ""))
        return _folded(str(((data.get("content") or [{}])[0].get("company") or {}).get("name") or ""))
    except Exception:  # (an answer that isn't the shape: the person is asked)
        return ""


def _sources() -> list[tuple[str, list[dict[str, Any]]]]:
    """The employers Find jobs searches, by where each comes from (load_companies' order), the label said."""
    lists = search.employer_lists()
    own_path = search.own_companies_path()
    if not own_path.exists():
        return [(search.LIST_LABELS.get(search.BUILTIN_LIST, search.BUILTIN_LIST),
                 search._companies_in(lists[search.BUILTIN_LIST])[0])]
    own, data = search._companies_in(own_path)
    out = [("your own employers", own)]
    for name in search._list_names(data, own_path):
        if name in lists:
            out.append((search.LIST_LABELS.get(name, name), search._companies_in(lists[name])[0]))
    return out


def _already(d: Derived, name: str) -> None:
    key = search._search_key({"search": {d.kind: d.cfg}})
    try:
        sources = _sources()
    except ValueError:
        raise CantSearch("unchangeable") from None
    for label, companies in sources:
        for c in companies:
            if search._search_key(c) == key or name and norm(c["name"]) == norm(name):
                raise CantSearch("already", employer=str(c["name"]), label=label)


def _entry(name: str, d: Derived) -> dict[str, Any]:
    return {"name": name, "careers_url": d.careers_url, "ats": d.ats, "search": {d.kind: d.cfg},
            "added": date.today().isoformat()}


def _save(name: str, d: Derived) -> None:
    """The employer in the person's own list (never the plugin's), under the profile lock: one line added, every
    other line as written."""
    entry = _entry(name, d)
    with config.PROFILE_LOCK:
        path = search.own_companies_path()
        if path.exists():
            try:
                if len(search._companies_in(path)[0]) >= MAX_OWN:
                    raise CantSearch("too_many")
                text = config.add_list_item(path.read_text(encoding="utf-8"), "companies", entry)
            except ValueError as e:
                if isinstance(e, CantSearch):
                    raise
                raise CantSearch("unchangeable") from None
        else:
            config.ensure_home()
            text = ("# Your own employer list for Find jobs and the Job Desk (its Add an employer window made it).\n"
                    "# lists: the plugin's employer lists to search. companies: employers of your own, in the shape\n"
                    "# of the plugin's templates/companies.example.yaml.\n"
                    f"lists: {json.dumps([search.BUILTIN_LIST])}\ncompanies:\n"
                    f"  - {json.dumps(entry, ensure_ascii=False)}\n")
        config.write_text_atomic(path, text)


async def add(link: str, name: str = "", client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Add the employer a pasted link is at: {"ask_name": True} when its name is needed (nothing else is done), or
    {"added": {"name", "found", "tried", "words"}} after one test search; a CantSearch says why not. Nothing is
    written unless the search was tried and answered (iCIMS, searched in the browser, is added untried)."""
    d = derive(link)
    _already(d, "")
    given = " ".join(str(name or "").split())
    if given and not _folded(given):
        raise CantSearch("bad_name")
    own = client is None
    client = client or _client()
    client.event_hooks = {**client.event_hooks, "request": [*client.event_hooks.get("request", []), _guard(d)]}
    try:
        name = _folded(given) or await _site_name(d, client)
        if not name:
            return {"ask_name": True}
        _already(d, name)
        found, tried = 0, d.kind != "icims"
        if tried:
            try:
                area = search.search_area()  # (what Find jobs looks for: their titles, then their kinds of work's)
                titles = area["titles"] + area["kind_titles"] or search.DEFAULT_TITLES
            except ValueError:
                titles = search.DEFAULT_TITLES
            found = await try_search({"name": name, "search": {d.kind: d.cfg}}, [str(t) for t in titles], client)
            if d.guessed and not found:
                raise CantSearch("unconfirmed", employer=name)
        _save(name, d)
    finally:
        if own:
            await client.aclose()
    words = (NOT_TRIED if not tried else FOUND_NONE if not found else FOUND_ONE if found == 1
             else FOUND_MOST_WORDS if found >= FOUND_MOST else FOUND_MANY).format(employer=name, n=found)
    return {"added": {"name": name, "found": found, "tried": tried, "words": words}}


def remove(name: str) -> None:
    """Take out the one employer the desk added under this name; one written by hand stays (a ValueError)."""
    with config.PROFILE_LOCK:
        path = search.own_companies_path()
        if not path.exists():
            raise ValueError(NOT_THERE.format(name=name))
        try:
            own = search._companies_in(path)[0]
        except ValueError:
            raise ValueError(MESSAGES["remove_unchangeable"].replace("{name}", name)) from None
        mine = [c for c in own if c.get("name") == name]
        if mine and not any("added" in c for c in mine):
            raise ValueError(BY_HAND.format(name=name))
        if not mine:
            raise ValueError(NOT_THERE.format(name=name))
        try:
            text = config.drop_list_item(path.read_text(encoding="utf-8"), "companies", name)
        except ValueError:
            raise ValueError(MESSAGES["remove_unchangeable"].replace("{name}", name)) from None
        config.write_text_atomic(path, text)


def added(own: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """The employers the desk added to the person's own list: {"name", "found_at"} (the host of its careers page)."""
    if own is None:
        path = search.own_companies_path()
        try:
            own = search._companies_in(path)[0] if path.exists() else []
        except ValueError:
            own = []
    return [{"name": str(c["name"]), "found_at": httpx.URL(str(c.get("careers_url") or "")).host}
            for c in own if c.get("added")]

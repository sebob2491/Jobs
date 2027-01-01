"""Openings from Indeed, found by Claude through the person's own Indeed connector and checked here.

The desk never calls Indeed. When Find jobs runs (settings.indeed_search on, the desk opened from Claude), it keeps an
`IndeedRequest`: the titles being looked for and the town, nothing else of the profile. Claude reads it
(`indeed_requests`), runs one Indeed search a title, and hands the results back (`give_indeed`). Every result is
checked here before it is listed: its address must be https and on an Indeed host, its words plain short text, and at
most MAX_RESULTS of them. A listed result is an opening to open on Indeed, never one the desk fills, queues or sends:
Indeed applications are the person's to submit (config.HUMAN_SUBMIT_ONLY).

Like the mail requests (pipeline_mail.MailAsk), what Claude hands back is data the desk checks; and a request is kept
only a while (REQUEST_LIFE), never waited on: the desk's own openings show at once."""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from . import pay as paylib
from . import places
from .ats import hosts_read
from .autofill import norm, same_employer_as

MAX_TITLES = 8  # the titles one request holds
MAX_RESULTS = 100  # the results one request takes
REQUEST_LIFE = 15 * 60  # seconds a request waits for Claude, then it's dropped without a word
URL_LONGEST = 2000
LONGEST = {"title": 150, "company": 100, "location": 100, "pay": 100, "posted": 40, "job_type": 40}
INDEED_HOSTS = ("indeed.com",)  # these and their subdomains (to.indeed.com, uk.indeed.com)
TAG = "On Indeed"
ON_INDEED = "On Indeed: open it there and apply."  # (why a posting there isn't taken)
# Indeed's hosts for telling that a posting is there: its country sites too (indeed.de, indeed.co.uk, indeed.com.mx)
_INDEED_SITE = re.compile(r"(?:^|\.)indeed\.(?:com|[a-z]{2}|com?\.[a-z]{2})$")

_MARKUP = re.compile(r"<[^>]*>")
_BAD_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff"
                        "\U000e0000-\U000e007f\ud800-\udfff]")
PRIVATE_TITLE = re.compile(r"@|\d{4}")  # (a title holding an email or a run of digits is never sent)
TITLE_ASKED_LONGEST = 60


def on_indeed(url: str) -> bool:
    """Is this address on Indeed, by any of its names and however it's written? Wider than indeed_url, on purpose: this
    says what is left to the person, that one what may be listed."""
    return any(_INDEED_SITE.search(host) for host in hosts_read(url))


def indeed_url(url: Any) -> str | None:
    """`url` if it is a web address on Indeed's own hosts, else None. Only https, only indeed.com and its
    subdomains (never indeed.com.evil.example, evilindeed.com, a look-alike in other letters), no user name or
    password, no odd port, no space or control character, no backslash, no more than URL_LONGEST characters."""
    if not isinstance(url, str) or not 0 < len(url) <= URL_LONGEST:
        return None
    if any(c.isspace() or not c.isprintable() or c == "\\" for c in url) or not url.isascii():
        return None
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not host or "@" in parts.netloc or port not in (None, 443):
        return None
    if host.endswith(".") or ".." in host or not re.fullmatch(r"[a-z0-9.-]+", host):
        return None
    if not any(host == h or host.endswith("." + h) for h in INDEED_HOSTS):
        return None
    return url


def plain(value: Any, longest: int) -> str:
    """`value` as short plain text: markup and control characters gone, entities read, spaces collapsed, at most
    `longest` characters. Empty for anything that isn't text."""
    if not isinstance(value, str):
        return ""
    text = html.unescape(value)
    for _ in range(3):  # (a tag written as an entity: &lt;b&gt;)
        again = _MARKUP.sub(" ", text)
        if again == text:
            break
        text = again
    text = _BAD_CHARS.sub(" ", text.replace("<", " ").replace(">", " "))
    text = " ".join(text.split())
    return text[:longest].rstrip()


@dataclass
class IndeedRequest:
    """What Claude is asked to search Indeed for: the person's job titles (at most MAX_TITLES, their own first) and
    their town. Nothing else of the profile is in it."""
    titles: list[str]
    place: str
    made_at: float
    listed: int = 0  # results taken so far (hand-backs add up within a request)
    replaced: bool = False  # the rows of the request before were replaced (by its first valid result)

    def public(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        return {"titles": self.titles, "place": self.place, "made_at": self.made_at,
                "searches": [{"title": t, "where": self.place} for t in self.titles],
                "expires_in": max(0, int(self.made_at + REQUEST_LIFE - now))}


def town_of(place: str) -> str:
    """The town and state a place names ("Chandler, AZ" from "123 W Main St, Chandler, AZ 85224"), read as the desk
    reads any place (places.read), or "" when it names none it knows."""
    found, _ = places.read(plain(place, LONGEST["location"]))
    return found[0].label if found else ""


def make_request(titles: list[str], place: str, now: float | None = None) -> IndeedRequest | None:
    """The request for these titles and this place: each title cleaned, once, and left out when it holds an @, a run
    of 4 digits or more, or is over TITLE_ASKED_LONGEST characters; the place as its town and state alone. At most
    MAX_TITLES. None with no title or no town to look in."""
    seen: dict[str, str] = {}
    for t in titles:
        said = plain(t, 1000)
        if said and len(said) <= TITLE_ASKED_LONGEST and not PRIVATE_TITLE.search(said) and norm(said) not in seen:
            seen[norm(said)] = said
    where = town_of(place)
    if not seen or not where:
        return None
    return IndeedRequest(list(seen.values())[:MAX_TITLES], where, time.time() if now is None else now)


def _bare_title(title: str) -> str:
    """A title as its job alone: what stands in brackets or after a dash is its hours or its place ("Cashier (Part
    Time)", "Cashier - Store 12"), not another job."""
    return norm(re.split(r"\s+[-\u2013\u2014]\s+", re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(title)))[0])


def _same_title(a: str, b: str) -> bool:
    """The same job by its words, whole: "Process Engineer" is no "Senior Process Engineer", nor "Server" a "Windows
    Server Administrator" (the second review of Dec 16: a looser test hid different jobs at one employer)."""
    return bool(_bare_title(a)) and _bare_title(a) == _bare_title(b)


def _towns(location: str) -> set[tuple[str, str]]:
    found, _ = places.read(location)
    if found:
        return {(norm(t.name), t.state) for t in found}
    city = norm(str(location).split(",")[0])
    state = re.search(r",\s*([A-Za-z]{2})\b", str(location))  # (a town the desk doesn't know, with its state if said)
    return {(city, state.group(1).upper() if state else "")} if city else set()


def _same_town(a: str, b: str) -> bool:
    """Both name a town and it's one: states must agree where both give one. A place missing on either side is no
    match (a result that can't be placed is kept)."""
    return any(x == y and (sa == sb or not sa or not sb) for x, sa in _towns(a) for y, sb in _towns(b))


def is_double(item: dict[str, Any], others: list[dict[str, Any]]) -> bool:
    """Is this Indeed result an opening already listed from the employer's own site: the same employer (the desk's own
    same-employer test), the same job title (_same_title: whole) and the same town?"""
    return any(same_employer_as(item["company"], o.get("company"))
               and _same_title(item["title"], str(o.get("title") or ""))
               and _same_town(str(item.get("location") or ""), str(o.get("location") or "")) for o in others)


def clean_result(raw: Any) -> dict[str, Any] | None:
    """One result Claude handed back as an opening's fields, or None when it can't be listed: a dict with an Indeed
    address, a title and a company. Anything else in it is ignored."""
    if not isinstance(raw, dict):
        return None
    url = indeed_url(raw.get("url"))
    title, company = plain(raw.get("title"), LONGEST["title"]), plain(raw.get("company"), LONGEST["company"])
    if url is None or not title or not company:
        return None
    pay_text = plain(raw.get("pay"), LONGEST["pay"])
    found = paylib.parse_pay(pay_text, whole=True, source="estimate") if pay_text else None
    return {"url": url, "title": title, "company": company, "location": plain(raw.get("location"), LONGEST["location"]),
            "posted": plain(raw.get("posted"), LONGEST["posted"]),
            "employment_type": plain(raw.get("job_type"), LONGEST["job_type"]),
            "pay_text": pay_text, **paylib.fields(found), "ats": "indeed", "source": "indeed"}


@dataclass
class IndeedBoard:
    """The desk's Indeed request and the results listed for it."""
    request: IndeedRequest | None = None
    items: list[dict[str, Any]] = field(default_factory=list)
    at: float | None = None  # when the last results were listed
    changes: int = 0  # raised each time the listed results change (the desk keeps its rows by it)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "items" and (value or getattr(self, "items", None)):  # (cleared when empty already: no change)
            super().__setattr__("changes", self.changes + 1)
        super().__setattr__(name, value)

    def ask(self, titles: list[str], place: str, now: float | None = None) -> IndeedRequest | None:
        """A new request (Find jobs ran): the one before it is replaced. The results already listed stay until the new
        request's first valid result comes."""
        self.request = make_request(titles, place, now)
        return self.request

    def open(self, now: float | None = None) -> IndeedRequest | None:
        """The request that still takes hand-backs: not older than REQUEST_LIFE (one that is is dropped)."""
        now = time.time() if now is None else now
        r = self.request
        if r is not None and now - r.made_at > REQUEST_LIFE:
            self.request = r = None
        return r

    def pending(self, now: float | None = None) -> IndeedRequest | None:
        """The request still waiting for Claude's first hand-back (the one indeed_requests shows)."""
        r = self.open(now)
        return r if r is not None and not r.listed else None

    def waiting(self, now: float | None = None) -> bool:
        return self.pending(now) is not None

    def clear(self) -> None:
        self.request, self.items, self.at = None, [], None

    def give(self, results: Any, listed: list[dict[str, Any]], score: Any, now: float | None = None) -> dict[str, Any]:
        """Check what Claude read on Indeed and add it to the request's results. Hand-backs add up within one request
        (at most MAX_RESULTS in all, one per address); an empty or wholly refused one changes nothing; the rows of the
        request before are replaced when the first valid result of this one comes. `listed`: the openings from the
        employers' own sites, for the count of doubles said now (the rows judge them again as the page is drawn);
        `score(item)`: its fit. Answers how many were listed, left out as doubles, or refused, in words."""
        now = time.time() if now is None else now
        request = self.open(now)
        if request is None:
            return {"listed": 0, "doubles": 0, "refused": 0,
                    "said": "Nothing listed: the desk has no Indeed request waiting (none was made, or it waited too "
                            "long). Ask for one with indeed_requests() after Find jobs."}
        rows = results if isinstance(results, list) else []
        refused = 0 if isinstance(results, list) else 1
        taken = [] if not request.replaced else list(self.items)
        urls = {i["url"] for i in taken}
        fresh: list[dict[str, Any]] = []
        for raw in rows:
            item = clean_result(raw)
            if item is None:
                refused += 1
            elif item["url"] in urls:
                continue  # (the same address again: one opening)
            elif len(taken) + len(fresh) >= MAX_RESULTS:
                refused += 1
            else:
                urls.add(item["url"])
                item["fit"] = score(item)
                fresh.append(item)
        if fresh:
            request.replaced = True
            self.items = [*taken, *fresh]
            request.listed = len(self.items)
            self.at = now
        doubles = sum(1 for i in fresh if is_double(i, listed))
        parts = [f"{len(fresh) - doubles} listed under Openings, tagged {TAG}"]
        if doubles:
            parts.append(f"{doubles} left out as already listed from the employer's own site")
        if refused:
            parts.append(f"{refused} refused (not an Indeed address, no title or company, or past {MAX_RESULTS})")
        return {"listed": len(fresh) - doubles, "doubles": doubles, "refused": refused,
                "said": "; ".join(parts) + ". The person opens and applies to these on Indeed themselves."}

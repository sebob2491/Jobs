"""A budget of requests for Find jobs, on a mock of the job systems with a virtual clock: the most requests, by job
system and by Workday data centre, for a person looking for starter work and one looking for technician work, on a
first search and on the next one 12 hours later. A change that asks a site for more fails it.

The mock stands in for every employer on the shipped lists. Its assumed counts are the ones measured on Dec 23
(openings in Arizona by each site's own filter) where there are some, and made up where there aren't: a Workday site
has AZ openings (AZ_OPENINGS, else 60), a title finds 4 to 38 of them, about one in twenty lists "3 Locations", an
Oracle site has 90 openings in Arizona (or 120 within the radius) and 150 for a title, a Phenom site has 120 by
place and 25 for a title, an Eightfold site 18 by place and 400 anywhere. A request takes 0.2 s or more (median
0.67 s), a browser page 6 s and then fails. Titles and places are made up from the request, so the same search
always asks the same. Nothing here touches the network."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import inspect
import json
import random
import re
import zlib
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
import yaml

from job_apply import config, places, recommend, server
from job_apply import search as s

PLACES = ["Phoenix", "Mesa", "Tempe", "Chandler", "Glendale", "Scottsdale", "Gilbert", "Peoria", "Surprise", "Tucson"]
# (measured Dec 23: a site's own count of openings in Arizona, and in all)
AZ_OPENINGS = {"bannerhealth": 1130, "honorhealth": 567, "asu": 121, "microchiphr": 72, "vanguard": 55, "lowes": 212,
               "topgolf": 23}
ALL_OPENINGS = {"bannerhealth": 1360, "honorhealth": 555, "asu": 125, "microchiphr": 538, "vanguard": 344,
                "lowes": 12192, "topgolf": 639}
STARTER_WORK = ["Cashier", "Sales Associate", "Team Member", "Barista", "Store Manager", "Pharmacist",
                "Overnight Stocker", "Assistant Manager", "Host", "Dishwasher", "Driver", "Deli Clerk"]
TECH_WORK = ["Field Service Technician", "Equipment Technician", "Customer Engineer", "Registered Nurse",
             "Accountant", "Software Engineer", "Process Engineer", "Project Manager", "Data Analyst",
             "Maintenance Technician", "Medical Assistant", "Buyer"]
POSTING = "Made-up posting text. " * 40
# (five days ago, as when the budget was measured: a fixed day grows old, and the ranking then reads other postings)
POSTED = (date.today() - timedelta(days=5)).isoformat()
BROWSER_PAGE = 6.0  # seconds, then it fails
WORKDAY_LIMIT = 40  # requests per 2 minutes per data centre before a 429 (assumed, only with `limiter`)


class VirtualLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to the next thing due, so a search of minutes takes seconds."""

    off = 0.0

    def time(self) -> float:
        return self.off

    def _run_once(self) -> None:
        if not self._ready and self._scheduled:
            due = [h._when for h in self._scheduled if not h._cancelled]
            if due:
                self.off = max(self.off, min(due))
        super()._run_once()


def _seeded(key: str) -> random.Random:
    return random.Random(zlib.crc32(key.encode()))


class MockSites:
    def __init__(self, persona: str, loop: VirtualLoop, limiter: bool = False) -> None:
        self.work = STARTER_WORK if persona == "starter" else TECH_WORK
        self.loop, self.limiter = loop, limiter
        self.log: list[tuple[str, str, int]] = []  # (kind, data centre, status)
        self.refused = 0
        self.speed = random.Random(5)
        self.windows: dict[tuple[str, int], int] = collections.defaultdict(int)
        self.browser_pages = 0

    def title(self, r: random.Random) -> str:
        return r.choice(self.work)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        host = url.hostname or ""
        dc = s.workday_centre(host)
        body = (json.loads(request.content)
                if request.content and request.headers.get("content-type", "").startswith("application/json") else {})
        status, js, text, headers, kind = 200, None, None, {}, "other"
        if dc:
            kind = "workday"
            if self.limiter:
                window = (dc, int(self.loop.off // 120))
                if self.windows[window] >= WORKDAY_LIMIT:
                    status, js = 429, {}
                    headers = {"Retry-After": str(int((window[1] + 1) * 120 - self.loop.off) + 1)}
                    self.refused += 1
                else:
                    self.windows[window] += 1
        if status == 200:
            if dc and url.path.endswith("/jobs") and request.method == "POST":
                js = self.workday_list(url.path.split("/")[3], host, body)
            elif dc:
                js = {"jobPostingInfo": {"title": "x", "location": "Phoenix, AZ", "additionalLocations": ["Tempe, AZ"],
                                         "jobDescription": POSTING, "jobReqId": "1"}}
            elif "oraclecloud" in host:
                kind = "oracle"
                js = self.oracle(str(request.url))
            elif url.path == "/widgets":
                kind, js = "phenom", self.phenom(host, body)
            elif "/api/pcsx/search" in url.path:
                kind, js = "eightfold", self.eightfold(str(request.url))
            elif "greenhouse" in host:
                kind = "greenhouse"
                r = _seeded(host + url.path)
                js = {"jobs": [{"id": i, "title": self.title(r), "location": {"name": r.choice(PLACES)}}
                               for i in range(150)], "title": "x", "content": POSTING,
                      "location": {"name": "Phoenix, AZ"}}
            elif "governmentjobs" in host:
                kind = "neogov"
                page = int(parse_qs(url.query).get("page", ["1"])[0])
                rows = "".join(f'<tr><th class="job-table-title" data-job-id="{page}{i}"><a class="item-details-link" '
                               f'href="/careers/x/jobs/{page}{i}/a">Custodian</a></th></tr>' for i in range(10))
                text = f'<span id="job-postings-number">70</span><table>{rows}</table>'
        self.log.append((kind, dc, status))
        await asyncio.sleep(max(0.2, self.speed.lognormvariate(-0.4, 0.35)))
        if js is None and text is None:
            text = f"<html><main><h1>Job</h1>{POSTING}</main></html>"
        if js is not None:
            return httpx.Response(status, json=js, headers=headers)
        return httpx.Response(status, text=text)

    def workday_list(self, tenant: str, host: str, body: dict) -> dict:
        q, offset, facets = body["searchText"], body["offset"], body["appliedFacets"]
        az, total = AZ_OPENINGS.get(tenant, 60), ALL_OPENINGS.get(tenant, 600)
        r = _seeded(f"{tenant}{q}{offset}")
        if q:
            n = min(az, _seeded(host + tenant + q).randint(4, 38)) * (1 if facets else 3)
        else:
            n = az if facets else total
        count = max(0, min(20, n - offset))
        return {
            "total": n if not offset else 0,
            "facets": [{"facetParameter": "locationMainGroup", "values": [
                {"facetParameter": "locationHierarchy2", "values": [
                    {"id": "az", "descriptor": "Arizona", "count": az},
                    {"id": "ca", "descriptor": "California", "count": 9}]}]}],
            "jobPostings": [{"title": self.title(r), "externalPath": f"/job/P/{tenant}-{r.randint(0, az * 3)}",
                             "locationsText": "3 Locations" if r.random() < .05 else r.choice(PLACES) + ", AZ",
                             "postedOn": f"Posted {r.randint(1, 30)} Days Ago", "bulletFields": [str(i)]}
                            for i in range(count)]}

    def oracle(self, url: str) -> dict:
        if "RequisitionDetails" in url or "Details" in url:
            return {"items": [{"Title": "x", "PrimaryLocation": "Phoenix, AZ, United States",
                               "ExternalDescriptionStr": POSTING, "Id": "1"}]}
        finder = unquote(url.split("finder=", 1)[1])
        said = dict(re.findall(r"(\w+)=([^,;]*)", finder))
        offset, limit = int(said.get("offset", 0)), int(said.get("limit", 25))
        by_place = "keyword" not in said
        placed, radius = "selectedLocationsFacet" in said, "radius" in said
        count = (120 if radius else 90 if placed else 3000) if by_place else 150
        r = _seeded(url)
        reqs = [{"Id": f"{r.randint(0, 5000)}", "Title": self.title(r), "PostedDate": POSTED,
                 "PrimaryLocation": (r.choice(PLACES) + ", AZ" if placed or radius or r.random() < .15
                                     else "Austin, TX") + ", United States"}
                for _ in range(max(0, min(limit, count - offset)))]
        item = {"TotalJobsCount": count, "SelectedLocationsFacet": "77" if placed else "",
                "locationsFacet": [{"Id": "77", "Name": "AZ, United States"}], "requisitionList": reqs}
        if radius:
            item.update(Latitude=float(said["latitude"]), Longitude=float(said["longitude"]),
                        Radius=float(said["radius"]), RadiusUnit=said["radiusUnit"])
        return {"items": [item]}

    def phenom(self, host: str, body: dict) -> dict:
        total = 120 if not body["keywords"] else 25
        r = _seeded(f"{host}{body['from']}{body['keywords']}")
        jobs = [{"title": self.title(r), "jobId": str(r.randint(0, 9999)),
                 "multi_location": [r.choice(PLACES) + ", Arizona, United States"], "postedDate": POSTED}
                for _ in range(max(0, min(body["size"], total - body["from"])))]
        return {"refineSearch": {"status": 200, "totalHits": total, "data": {"jobs": jobs}}}

    def eightfold(self, url: str) -> dict:
        query = parse_qs(urlsplit(url).query)
        placed = "Arizona" in query.get("location", [""])[0]
        r = _seeded(url)
        total = 18 if placed else 400
        start = int(query.get("start", ["0"])[0])
        rows = [{"name": self.title(r), "id": r.randint(0, 99999),
                 "locations": ["Phoenix, AZ" if placed or r.random() < .05 else "Austin, TX"]}
                for _ in range(max(0, min(10, total - start)))]
        return {"data": {"count": total, "positions": rows}}


def write_person(persona: str) -> None:
    """The person's profile and lists, in the desk's folder."""
    titles = config.starter_titles() if persona == "starter" else list(s.DEFAULT_TITLES)
    if persona == "one title":  # (a technician looking for one title: what costs a site least)
        titles = ["field service technician"]
    profile = {"personal": {"first_name": "Avery", "last_name": "Example", "email": "avery@example.com",
                            "address": {"city": "Phoenix", "state": "AZ", "country": "United States"}},
               "preferences": {"titles": titles, "locations": ["Phoenix, AZ"]},
               "work_history": [{"title": "Cashier" if persona == "starter" else "Equipment Technician",
                                 "company": "Example", "start": "2023-05", "end": "present"}]}
    home = Path(config.home())
    (home / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    lists = ["hourly-chains", "phoenix-hourly-local"] if persona == "starter" else ["semiconductor-az", "phoenix-metro"]
    (home / "companies.yaml").write_text(yaml.safe_dump({"lists": lists, "companies": []}), encoding="utf-8")


def measure(persona: str, *, limiter: bool = False, miles: int | None = None, offset: float = 0.0) -> list[dict]:
    """Two searches as the desk makes them, the second 12 hours after the first: for each, the requests (by job
    system, by Workday data centre), the virtual seconds, when matching openings showed, and the results."""
    write_person(persona)
    loop = VirtualLoop()
    loop.off = offset  # (where in the limiter's two minutes the first search starts)
    asyncio.set_event_loop(loop)
    sites = MockSites(persona, loop, limiter)
    wall = 1_790_000_000.0
    patch = pytest.MonkeyPatch()
    patch.setattr(s, "_now", lambda: loop.off)
    patch.setattr(s, "_today", lambda: wall + loop.off)
    real = httpx.AsyncClient

    class Client(real):  # type: ignore[misc, valid-type]
        def __init__(self, **kw):
            kw["transport"] = httpx.MockTransport(sites.handle)
            super().__init__(**kw)

    patch.setattr(httpx, "AsyncClient", Client)

    async def page(*args, **kwargs):
        sites.browser_pages += 1
        await asyncio.sleep(BROWSER_PAGE)
        raise RuntimeError("no browser in the mock")

    for name in ("capture_json", "frames_html", "listing_pages", "background_html", "background_page"):
        patch.setattr(server.browser, name, page)

    async def one() -> dict:
        profile = config.Profile.load()
        shows: list[tuple[float, int]] = []
        start = loop.off
        del sites.log[:]
        sites.refused = 0

        async def run(query, location, limit):
            return await server.search_company_jobs(query, location=location, limit_per_company=limit)

        def progress(said) -> None:
            shows.append((loop.off - start, sum(1 for r in said.rows() if r.get("title_match"))))

        async def hard(url):
            await page(url)

        within = getattr(s, "within_distance", None)
        with s.hourly_kept(), within(miles) if within and miles else contextlib.nullcontext():
            told = ({"on_progress": progress}
                    if "on_progress" in inspect.signature(recommend.recommend).parameters else {})
            out = await recommend.recommend(profile, run, limit_per_company=10, read_postings=40, fetch_hard=hard,
                                            **told)
        most = max((n for _, n in shows), default=0)
        reached = {label: next((t for t, n in shows if n >= want), None)
                   for label, want in (("first", 1), ("fifth", 5), ("half", (most + 1) // 2))}
        return {"requests": len(sites.log), "seconds": loop.off - start, **reached,
                "by_kind": dict(collections.Counter(kind for kind, _, _ in sites.log)),
                "by_centre": dict(collections.Counter(dc.split(".")[0] for _, dc, _ in sites.log if dc)),
                "refused": sites.refused, "browser_pages": sites.browser_pages,
                "results": len(out["results"]),
                "recommended": sum(1 for r in out["results"] if r["fit"]["recommended"])}

    async def both() -> list[dict]:
        first = await one()
        loop.off += 12 * 3600
        return [first, await one()]

    try:
        return loop.run_until_complete(both())
    finally:
        patch.undo()
        loop.close()
        asyncio.set_event_loop(None)


# The most requests each search may make: what it made when written (Dec 25, the employers added that day among
# them; an ordinary Oracle or Eightfold site is asked for each title wherever its openings are, then by place, and an
# Eightfold title's first 200 openings are read once a week) and a twentieth for a change of order.
# (Raise one only for a reason a person can read in the change: an employer added to a list, say. Edward Jones, read by
# its Oracle site since 0.4.86 and not by its own page, moved a few of the technician's from "other" to "oracle".)
BUDGET: dict[tuple[str, int], dict[str, dict[str, int]]] = {
    ("starter", 0): {
        "first_kinds": {"eightfold": 9, "neogov": 9, "oracle": 76, "other": 76, "phenom": 19, "workday": 119},
        "first_centres": {"wd1": 42, "wd3": 7, "wd5": 52, "wd501": 5, "wd504": 15},
        "later_kinds": {"eightfold": 9, "neogov": 9, "oracle": 17, "phenom": 19, "workday": 84},
        "later_centres": {"wd1": 29, "wd3": 5, "wd5": 39, "wd501": 3, "wd504": 11},
    },
    ("starter", 25): {
        "first_kinds": {"eightfold": 9, "neogov": 9, "oracle": 63, "other": 79, "phenom": 19, "workday": 120},
        "first_centres": {"wd1": 42, "wd3": 7, "wd5": 53, "wd501": 5, "wd504": 15},
        "later_kinds": {"eightfold": 9, "neogov": 9, "oracle": 9, "phenom": 19, "workday": 84},
        "later_centres": {"wd1": 29, "wd3": 5, "wd5": 39, "wd501": 3, "wd504": 11},
    },
    ("technician", 0): {
        "first_kinds": {"eightfold": 420, "greenhouse": 11, "oracle": 118, "other": 96, "phenom": 5, "workday": 291},
        "first_centres": {"wd1": 166, "wd108": 12, "wd115": 8, "wd12": 18, "wd3": 38, "wd5": 51},
        "later_kinds": {"eightfold": 63, "greenhouse": 6, "oracle": 51, "other": 88, "phenom": 5, "workday": 167},
        "later_centres": {"wd1": 97, "wd108": 9, "wd115": 5, "wd12": 11, "wd3": 20, "wd5": 28},
    },
    ("one title", 0): {
        "first_kinds": {"eightfold": 105, "greenhouse": 39, "oracle": 53, "other": 48, "phenom": 2, "workday": 187},
        "first_centres": {"wd1": 111, "wd108": 9, "wd115": 5, "wd12": 11, "wd3": 25, "wd5": 30},
        "later_kinds": {"eightfold": 16, "greenhouse": 6, "oracle": 16, "other": 26, "phenom": 2, "workday": 80},
        "later_centres": {"wd1": 48, "wd108": 4, "wd115": 2, "wd12": 4, "wd3": 12, "wd5": 14},
    },
}


def over(made: dict[str, int], most: dict[str, int]) -> dict[str, tuple[int, int]]:
    return {k: (n, most.get(k, 0)) for k, n in made.items() if n > most.get(k, 0)}


@pytest.mark.slow
@pytest.mark.parametrize("persona, miles", [("starter", None), ("starter", 25), ("technician", None),
                                            ("one title", None)])
def test_find_jobs_asks_no_more_than_the_budget(persona, miles, monkeypatch):
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT", raising=False)  # (the keeps are part of what is measured)
    first, later = measure(persona, miles=miles)
    budget = BUDGET[(persona, miles or 0)]
    for when, run in (("first", first), ("later", later)):
        assert not over(run["by_kind"], budget[f"{when}_kinds"]), (when, over(run["by_kind"], budget[f"{when}_kinds"]))
        assert not over(run["by_centre"], budget[f"{when}_centres"]), (when, over(run["by_centre"],
                                                                                  budget[f"{when}_centres"]))


# ------------------------------------------------- one employer's site, small and large

HOME = places.Place("Phoenix", "AZ", 33.4484, -112.074)
FOUR = ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler", "Delta Wrangler"]


def one_site(kind: str, titles: int, finds: int, in_state: int, area: int = 0, miles: int | None = None) -> list[int]:
    """The requests an Oracle or Eightfold employer (not an hourly one) is sent by a search for `titles` titles and by
    the same search 12 hours later. Each title finds `finds` openings, `in_state` of them in the area; an Oracle site
    has `area` openings there in all."""
    asked: list[str] = []

    def rows(start: int, most: int, count: int, here: int) -> list[tuple[str, str]]:
        return [(f"{start + i}", "Phoenix, AZ" if start + i < here else "Austin, TX")
                for i in range(max(0, min(most, count - start)))]

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        asked.append(url)
        if kind == "eightfold":
            query = parse_qs(urlsplit(url).query, keep_blank_values=True)
            count = in_state if query["location"][0] else finds
            got = rows(int(query["start"][0]), 10, count, in_state)
            return httpx.Response(200, json={"data": {"count": count, "positions": [
                {"name": query["query"][0], "id": f"{query['query'][0]} {i}", "locations": [where]}
                for i, where in got]}})
        said = dict(re.findall(r"(\w+)=([^,;]*)", unquote(url.split("finder=", 1)[1])))
        by_place = "radius" in said or "selectedLocationsFacet" in said
        count = finds if "keyword" in said else area if by_place else 5000
        got = rows(int(said.get("offset", 0)), int(said["limit"]), count, area if by_place else in_state)
        item = {"TotalJobsCount": count, "SelectedLocationsFacet": said.get("selectedLocationsFacet", ""),
                "locationsFacet": [{"Id": "77", "Name": "AZ, United States"}],
                "requisitionList": [{"Id": i, "Title": said.get("keyword", "Clerk"), "PrimaryLocation": where + ", US"}
                                    for i, where in got]}
        if "radius" in said:
            item.update(Latitude=float(said["latitude"]), Longitude=float(said["longitude"]),
                        Radius=float(said["radius"]))
        return httpx.Response(200, json={"items": [item]})

    site = ({"oracle": {"host": "acme.fa.us2.oraclecloud.com", "site": "CX_1"}} if kind == "oracle" else
            {"eightfold": {"host": "acme.eightfold.ai", "domain": "acme.com"}})

    async def search() -> int:
        del asked[:]
        within = getattr(s, "within_distance", None)
        with within(miles) if within and miles else contextlib.nullcontext():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                out = await s.search_companies(" | ".join(FOUR[:titles]), location="Phoenix, AZ", limit=10,
                                               client=client, companies=[{"name": "Acme", "search": site}], near=HOME)
        assert not out["errors"] and bool(out["results"]) is bool(in_state)
        return len(asked)

    return [asyncio.run(search()) for _ in range(2)]


# (site; titles; the openings each finds; those in the area; an Oracle site's openings there in all, and the miles) ->
# the requests the code before the package (commit 22d4f0b) sent, each search, and those sent now, first and later
ONE_SITE = [
    # small: a title's whole answer is one page
    ("oracle", 1, 5, 2, 12, None, 1, (1, 1)),
    ("oracle", 4, 5, 2, 12, None, 4, (4, 4)),
    ("oracle", 1, 5, 2, 900, 25, 1, (1, 1)),
    ("oracle", 4, 5, 2, 900, 25, 4, (4, 4)),
    ("oracle", 4, 5, 2, 900, None, 4, (4, 4)),
    ("eightfold", 1, 5, 2, 0, None, 1, (1, 1)),
    ("eightfold", 4, 5, 2, 0, None, 4, (4, 4)),
    ("eightfold", 4, 5, 0, 0, None, 4, (4, 4)),
    # between
    ("oracle", 4, 150, 20, 900, 25, 24, (4, 4)),
    ("eightfold", 4, 45, 20, 0, None, 20, (20, 20)),
    ("eightfold", 1, 60, 58, 0, None, 6, (6, 6)),
    # large
    ("oracle", 1, 600, 80, 900, 25, 8, (6, 6)),
    ("oracle", 4, 600, 80, 900, 25, 32, (9, 9)),
    ("oracle", 4, 600, 80, 900, None, 32, (10, 10)),
    ("oracle", 1, 3000, 80, 1500, None, 8, (3, 1)),  # (more there than is read by place: remembered)
    ("eightfold", 1, 400, 18, 0, None, 20, (20, 3)),
    ("eightfold", 4, 400, 18, 0, None, 80, (80, 12)),  # (read whole once a week: is any of them without a state?)
    ("eightfold", 4, 400, 300, 0, None, 80, (80, 80)),
]


@pytest.mark.parametrize("kind, titles, finds, in_state, area, miles, before, now", ONE_SITE)
def test_no_oracle_or_eightfold_site_is_asked_more_than_before_the_package(job_apply_home, monkeypatch, kind, titles,
                                                                           finds, in_state, area, miles, before, now):
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT", raising=False)
    made = one_site(kind, titles, finds, in_state, area, miles)
    assert max(made) <= before and tuple(made) == now


# ------------------------------------------------- a Workday data centre that rests

def test_a_data_centres_rest_is_never_counted_against_the_employers_waiting_behind_it(job_apply_home, monkeypatch):
    """Sixty employers on one data centre, which asks every fortieth time to be left 40 s: a request took its place
    among the four sent at once and stood through the rest with it, so those behind it waited for a place, which no
    employer's time leaves out, and seven were stopped at 120 s, never asked."""
    loop = VirtualLoop()
    asyncio.set_event_loop(loop)
    monkeypatch.setattr(s, "_now", lambda: loop.off)
    monkeypatch.setattr(s, "_today", lambda: 1_790_000_000.0 + loop.off)
    for kept in (s._SITES, s._RESTS, s._STRIKES, s._LIMITED, s._CENTRE_LAST, getattr(s, "_CENTRE_SENT", {})):
        kept.clear()
    sites = MockSites("technician", loop)
    starts: list[float] = []
    rests: list[tuple[float, float]] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        starts.append(loop.off)
        if len(starts) % 40 == 0:
            await asyncio.sleep(0.3)
            rests.append((loop.off, loop.off + 40))
            return httpx.Response(429, headers={"Retry-After": "40"})
        return await sites.handle(request)

    async def go() -> dict:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await s.search_companies(" | ".join(TECH_WORK[:3] + ["Buyer"]), location="AZ", limit=10,
                                            client=client, companies=[
                {"name": f"E{i}", "search": {"workday": f"https://e{i}.wd1.myworkdayjobs.com/en-US/Careers"}}
                for i in range(60)])

    try:
        out = loop.run_until_complete(go())
    finally:
        loop.close()
        asyncio.set_event_loop(None)
        for kept in (s._RESTS, s._STRIKES, s._LIMITED, s._CENTRE_LAST, getattr(s, "_CENTRE_SENT", {})):
            kept.clear()
    assert len(rests) > 2 and not [e for e in out["errors"].values() if "took over" in e]
    assert not [t for t in starts for a, b in rests if a < t < b - 0.01]  # (none sent in a rest)
    paced = [t for t in starts if t > rests[0][0]]
    assert min(b - a for a, b in zip(paced, paced[1:])) >= s.WORKDAY_PAUSE - 1e-6


def test_a_slow_data_centres_four_places_are_never_counted_against_the_employers_waiting_for_one(job_apply_home,
                                                                                                 monkeypatch):
    """Sixty employers on one data centre that takes 6 s an answer: four are asked at once, and the wait for a place
    among the four was counted in each one's two minutes, so many were stopped with their titles half asked."""
    loop = VirtualLoop()
    asyncio.set_event_loop(loop)
    monkeypatch.setattr(s, "_now", lambda: loop.off)
    monkeypatch.setattr(s, "_today", lambda: 1_790_000_000.0 + loop.off)
    for kept in (s._SITES, s._RESTS, s._STRIKES, s._LIMITED, s._CENTRE_LAST, s._CENTRE_SENT):
        kept.clear()
    sites = MockSites("technician", loop)
    flying = most = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal flying, most
        flying += 1
        most = max(most, flying)
        try:
            await asyncio.sleep(6)
        finally:
            flying -= 1
        return await sites.handle(request)

    async def go() -> dict:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            companies = [{"name": f"E{i}", "search": {"workday": f"https://e{i}.wd1.myworkdayjobs.com/en-US/Careers"}}
                         for i in range(60)]
            return await s.search_companies(" | ".join(TECH_WORK[:4]), location="AZ", limit=10, client=client,
                                            companies=companies)

    try:
        out = loop.run_until_complete(go())
    finally:
        loop.close()
        asyncio.set_event_loop(None)
    assert most == 4 and out["errors"] == {}, (loop.off, len(out["errors"]))

"""search_company_jobs against canned responses shaped like each ATS's public API.
The shapes follow what the live smoke test (scripts/live_smoke.py) saw on real sites."""

import asyncio
import collections
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
import yaml

from job_apply import config, places, postings
from job_apply.postings import fetch_posting
import job_apply.search as search_module
from job_apply.search import (_workday_location_facets, alternatives, eightfold_page_url, location_matches,
                              location_terms, search_companies, title_matches)

COMPANIES = [
    {"name": "Workday Co", "search": {"workday": "https://wdco.wd1.myworkdayjobs.com/External"}},
    {"name": "Greenhouse Co", "search": {"greenhouse": "ghco"}},
    {"name": "Lever Co", "search": {"lever": "leverco"}},
    {"name": "Eightfold Co", "search": {"eightfold": {"host": "careers.efco.com", "domain": "efco.com"}}},
    {"name": "SR Co", "search": {"smartrecruiters": "SRCO1"}},
    {"name": "Oracle Co", "search": {"oracle": {"host": "abcd.fa.us2.oraclecloud.com", "site": "CX_1"}}},
    {"name": "Browser Co", "careers_url": "https://careers.browserco.com"},
    {"name": "Broken Co", "search": {"greenhouse": "broken"}},
    {"name": "Odd Lever Co", "search": {"lever": "oddco"}},
    {"name": "Workday Site Co", "search": {"workday": "https://wd1.myworkdaysite.com/recruiting/wsco/WS_Careers"}},
    {"name": "AS Co", "search": {"applicantstack": "asco"}},
    {"name": "iCIMS Co", "search": {"icims": "careers-icco"}},
    {"name": "Paycom Co", "search": {"paycom": "PAYCOMKEY"}},
    {"name": "UKG Co", "search": {"ukg": "https://recruiting2.ultipro.com/UKGCO/JobBoard/b0a4d/"}},
]
# SCREEN SPE USA's board: one table of every opening, title and location
AS_BOARD = """<h1>Job Openings</h1><table class="table"><thead><tr><th>Job Title</th><th>Location</th></tr></thead><tbody>
<tr><td><a href="/x/detail/a2ejxq3cpz4b">Field Service Engineer - Chandler</a></td><td>Chandler, AZ</td></tr>
<tr><td><a href="/x/detail/a2ejxq3c5xpg">Field Service Engineer - Austin</a></td><td>Austin, TX</td></tr>
<tr><td><a href="/x/detail/a2ejxq3tau2q">Administrative Coordinator &amp; Translator - Hillsboro</a></td><td>Hillsboro, OR</td></tr>
</tbody></table>"""  # noqa: E501
# Daifuku's iCIMS portal: the search results inside its frame (in_iframe=1)
ICIMS_ROW = """<div class="row">
 <div class="col-xs-6 header left"> <span class="sr-only field-label">Job Locations</span> <span> {where}</span> </div>
 <div class="col-xs-6 header right"> <span class="sr-only field-label">Posted Date</span>
  <span title="9/24/2026 6:18 PM"> 2 weeks ago<span class="sr-only">(9/24/2026 6:18 PM)</span></span> </div>
 <div class="col-xs-12 title"> <a href="https://careers-icco.icims.com/jobs/{id}/{slug}/job?in_iframe=1"
   class="iCIMS_Anchor" title="{id} - {title}"><span class="sr-only field-label">External Title</span> <h3>{title}</h3></a> </div>
</div>"""  # noqa: E501
ICIMS_PAGE = ('<div class="iCIMS_JobsTable">'
              + ICIMS_ROW.format(where="US-AZ-Chandler", id=19224, slug="field-service-engineer-1",
                                 title="Field Service Engineer 1")
              + ICIMS_ROW.format(where="US-MI-Novi", id=21882, slug="apus-controls-engineer-iii",
                                 title="Controls Engineer III")
              + '</div><a href="https://careers-icco.icims.com/jobs/intro?in_iframe=1">Welcome page</a>')
seen: list[httpx.Request] = []

WD_FACETS = [{"facetParameter": "locationMainGroup", "descriptor": "Locations", "values": [
    {"facetParameter": "locations", "descriptor": "Locations", "values": [
        {"descriptor": "Chandler, AZ", "id": "loc-chandler", "count": 25},
        {"descriptor": "Hillsboro, OR", "id": "loc-hillsboro", "count": 15}]}]},
    {"facetParameter": "jobFamilyGroup", "descriptor": "Job Category", "values": [
        {"descriptor": "Arizona Operations", "id": "not-a-location", "count": 3}]}]


# a filter whose value is the state itself (kept a week; a list of towns isn't)
STATE_FACETS = [{"facetParameter": "locations", "descriptor": "Locations",
                 "values": [{"descriptor": "Arizona", "id": "loc-chandler", "count": 25}]}]


def workday(body: dict) -> httpx.Response:
    assert body["limit"] <= 20 and "searchText" in body
    offset, facets = body["offset"], body["appliedFacets"]
    if facets:
        assert facets == {"locations": ["loc-chandler"]}
        count, where = 25, "Chandler, AZ"
    else:
        count, where = 40, None
    page = [
        {"title": f"Field Service Engineer {offset + i}", "externalPath": f"/job/X/FSE_R{offset + i}",
         "locationsText": where or ("2 Locations" if i % 5 == 4 else "Chandler, AZ" if i % 2 == 0 else "Hillsboro, OR"),
         "postedOn": "Posted Today",
         "bulletFields": [f"R{offset + i}"]}
        for i in range(min(20, max(0, count - offset)))
    ]
    out = {"jobPostings": page}
    if offset == 0:  # real Workday sends total (and facets) on the first page only
        out["total"] = count
        if not facets:
            out["facets"] = WD_FACETS
    return httpx.Response(200, json=out)


def handler(request: httpx.Request) -> httpx.Response:
    seen.append(request)
    url = str(request.url)
    if url.startswith("https://wdco.wd1.myworkdayjobs.com/wday/cxs/wdco/External/jobs"):
        return workday(json.loads(request.content))
    if url == "https://boards-api.greenhouse.io/v1/boards/ghco/jobs":
        return httpx.Response(200, json={"jobs": [
            {"id": 1, "title": "Field Service Engineer II", "absolute_url": "https://www.ghco.com/careers?gh_jid=1",
             "location": {"name": "US > Arizona > Phoenix"}, "updated_at": "2026-10-01T00:00:00Z"},
            {"id": 2, "title": "Accountant", "absolute_url": "https://www.ghco.com/careers?gh_jid=2",
             "location": {"name": "Phoenix, AZ"}},
            {"id": 3, "title": "Equipment Engineering Technician",
             "absolute_url": "https://job-boards.greenhouse.io/ghco/jobs/3",
             "location": {"name": "Multiple Locations"}},
            {"id": 4, "title": "Field Service Engineer", "absolute_url": "https://job-boards.greenhouse.io/ghco/jobs/4",
             "location": {"name": "Remote - US"}},
        ]})
    if url.startswith("https://api.lever.co/v0/postings/leverco"):
        return httpx.Response(200, json=[
            {"id": "abc", "text": "Field Service Engineer", "hostedUrl": "https://jobs.lever.co/leverco/abc",
             "categories": {"location": "Tempe, AZ"}, "createdAt": 1790000000000},
            {"id": "def", "text": "Field Service Engineer", "hostedUrl": "https://jobs.lever.co/leverco/def",
             "categories": {"location": "Austin, TX"}},
        ])
    if url.startswith("https://api.lever.co/v0/postings/oddco"):
        return httpx.Response(200, json={"ok": False, "error": "Document not found"})
    if url.startswith("https://careers.efco.com/api/pcsx/search"):
        assert request.headers["Referer"] == "https://careers.efco.com/careers"
        start = int(request.url.params["start"])
        positions = [
            {"id": 100 + start + i, "name": "Field Service Engineer 2", "locations": ["Chandler, AZ, United States"],
             "positionUrl": f"/careers/job/{100 + start + i}", "postedTs": 1790000000}
            for i in range(10)
        ] if start < 10 else []
        return httpx.Response(200, json={"status": 200, "data": {"count": 10, "positions": positions}})
    if url.startswith("https://api.smartrecruiters.com/v1/companies/SRCO1/postings"):
        return httpx.Response(200, json={"totalFound": 2, "content": [
            {"id": "744000001", "name": "Regional Lead - Installs", "refNumber": "REF1",
             "releasedDate": "2026-09-30T10:00:00Z", "location": {"city": "Chandler", "region": "AZ", "country": "us"}},
            {"id": "744000002", "name": "Install Engineer",
             "location": {"city": "Phoenix", "region": "AZ", "country": None}}]})
    if url.startswith("https://abcd.fa.us2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"):
        # exactly the request the career site makes, or Oracle ignores the keyword
        assert "finder=findReqs;siteNumber=CX_1,facetsList=WORK_LOCATIONS%3B" in url
        if "keyword=" not in url:  # (by place: this site lists none of its places)
            return httpx.Response(200, json={"items": [{"TotalJobsCount": 3, "requisitionList": []}]})
        assert ("keyword=%22field%20service%22,sortBy=RELEVANCY" in url
                or "keyword=%22equipment%20engineer%22,sortBy=RELEVANCY" in url) and "offset" not in url
        return httpx.Response(200, json={"items": [{"TotalJobsCount": 3, "requisitionList": [
            {"Id": "25011541", "Title": "Equipment Engineer", "PrimaryLocation": "Phoenix, AZ, United States",
             "PostedDate": "2026-09-29", "workLocation": [{"TownOrCity": "Phoenix", "Region2": "AZ", "Country": "US"}]},
            # only a country as the primary location; the site is in the expanded locations
            {"Id": "25011323", "Title": "Field Service Technician", "PrimaryLocation": "United States",
             "secondaryLocations": [{"Name": "Richardson, TX, United States", "CountryCode": "US"}]},
            {"Id": "25011777", "Title": "Field Service Technician", "PrimaryLocation": "Austin, TX, United States",
             "otherWorkLocations": [{"LocationName": "TUC-1", "TownOrCity": "Tucson", "Region2": "AZ",
                                     "Country": "US"}]},
        ]}]})
    if url.startswith("https://wd1.myworkdaysite.com/wday/cxs/wsco/WS_Careers/jobs"):
        return httpx.Response(200, json={"total": 1, "jobPostings": [
            {"title": "Field Service Engineer 1", "externalPath": "/job/Phoenix-AZ/Field-Service-Engineer-1_R1",
             "locationsText": "Phoenix, AZ", "postedOn": "Posted Today", "bulletFields": ["R1"]}]})
    if url == "https://asco.applicantstack.com/x/openings":
        return httpx.Response(200, text=AS_BOARD)
    if url == "https://boards-api.greenhouse.io/v1/boards/broken/jobs":
        return httpx.Response(404, json={"status": 404})
    raise AssertionError(f"unexpected request {request.method} {url}")


def run_search(**kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_companies(client=client, companies=COMPANIES, **kw)
    return asyncio.run(go())


def test_helpers():
    assert alternatives("field service | equipment engineer") == ["field service", "equipment engineer"]
    assert alternatives("a OR b") == ["a", "b"]
    assert title_matches("Field Service Engineer II", "field service")
    assert title_matches("Equipment Engineering Technician", "field service | equipment engineer")
    assert not title_matches("Accountant", "field service | equipment engineer")

    az = location_terms("AZ")
    assert az[:2] == ["az", "arizona"] and {"phoenix", "chandler", "tempe"} <= set(az)  # metro cities count too
    assert location_terms("Phoenix|Chandler") == ["phoenix", "chandler", "in:az"]  # another state's Phoenix isn't it
    assert location_terms("arizona")[:2] == ["arizona", "az"]
    assert location_matches("Chandler (Office)", az) is True  # NXP lists only the city
    assert location_matches("AZ - Chandler", az) is True
    assert location_matches("US-AZ-Chandler", az) is True
    assert location_matches("US > Arizona > Phoenix", az) is True
    assert location_matches("Hillsboro, OR", az) is False
    for broad in ("3 Locations", "", "Remote", "Remote - US", "United States (Remote)", "United States", "USA"):
        assert location_matches(broad, az) is None, broad
    assert location_matches("Remote - Arizona", az) is True
    assert location_matches("Remote, Japan", az) is False
    assert location_matches("Remote - Staffordshire, United Kingdom", az) is False
    # a metro city's name in another state isn't the area
    for elsewhere in ("Peoria, IL", "Glendale, California", "Chandler, TX", "Mesa, CO", "Surprise, NE"):
        assert location_matches(elsewhere, az) is False, elsewhere
    for here in ("Peoria, AZ", "Glendale, Arizona", "Austin, TX; Chandler, AZ", "PHOENIX AZ", "Chandler (AZ)"):
        assert location_matches(here, az) is True, here
    assert eightfold_page_url({"host": "careers.x.com", "domain": "x.com"}, "field service | equipment", "AZ") == \
        "https://careers.x.com/careers?query=field+service+equipment&domain=x.com&location=Arizona%2C+United+States"



def test_hr_and_human_resources_are_the_same_in_a_title():
    """HR searches on the Phoenix list (Oct 2026): "HR Business Partner" is a human resources
    job, and "Human Resources Generalist" an HR generalist's. "HR" is a whole word: a nurse's
    "36 Hrs" isn't HR."""
    assert title_matches("HR Business Partner", "human resources | recruiter")
    assert title_matches("Human Resources Generalist", "hr generalist")
    assert title_matches("Sr. Human Resource Coordinator", "hr coordinator")
    assert title_matches("HR/Payroll Specialist", "human resources")
    assert title_matches("Human Resources Manager", "resources")  # each word still counts alone
    assert title_matches("Human Resource Planner", "resource planner")
    assert not title_matches("Housekeeping Associate", "human resources | hr generalist")
    assert not title_matches("Hospital Unit Clerk", "hr")
    assert not title_matches("Registered Nurse - 36 Hrs Nights", "human resources | hr")
    assert not title_matches("Pharmacy Tech 32 Hrs/Wk", "hr | recruiter")
    assert not title_matches("Registered Nurse - ICU - 12 Hr Nights", "human resources | hr generalist")
    assert not title_matches("Security Officer 24 Hr Shift", "hr")

def test_search_all_backends():
    seen.clear()
    out = run_search(query="field service | equipment engineer", location="AZ", limit=20)
    by_company: dict[str, list] = {}
    for r in out["results"]:
        by_company.setdefault(r["company"], []).append(r)

    wd = by_company["Workday Co"]
    assert len(wd) == 20 and all(r["location"] == "Chandler, AZ" for r in wd)  # Workday's own AZ filter applied
    wd_calls = [json.loads(r.content) for r in seen if "myworkdayjobs" in str(r.url)]
    # per title (two of them, and the filter lists towns, not the state): the unfiltered page that shows the filter,
    # asked under the title, then the filtered pages (25 jobs = 2 pages)
    assert [c["appliedFacets"] != {} for c in wd_calls] == [False, True, True, False, True, True]
    assert [c["offset"] for c in wd_calls] == [0, 0, 20, 0, 0, 20]

    gh = {r["title"]: r for r in by_company["Greenhouse Co"]}
    assert set(gh) == {"Field Service Engineer II", "Equipment Engineering Technician", "Field Service Engineer"}
    assert gh["Field Service Engineer II"]["url"] == "https://job-boards.greenhouse.io/ghco/jobs/1"
    assert gh["Field Service Engineer II"]["company_url"] == "https://www.ghco.com/careers?gh_jid=1"
    assert "company_url" not in gh["Equipment Engineering Technician"]
    assert (gh["Equipment Engineering Technician"]["notes"]
            == ["location given as 'Multiple Locations'; check the posting"])
    assert gh["Field Service Engineer"]["notes"] == ["location given as 'Remote - US'; check the posting"]
    assert sum("greenhouse" in str(r.url) and "ghco" in str(r.url) for r in seen) == 1  # whole board, fetched once

    assert [r["url"] for r in by_company["Lever Co"]] == ["https://jobs.lever.co/leverco/abc"]
    assert by_company["Lever Co"][0]["posted"] == "2026-09-21"
    ef = by_company["Eightfold Co"]
    assert len(ef) == 10 and ef[0]["url"].startswith("https://careers.efco.com/careers/job/1")
    sr = {r["url"]: r for r in by_company["SR Co"]}
    assert sr["https://jobs.smartrecruiters.com/SRCO1/744000001"]["location"] == "Chandler, AZ, US"
    assert sr["https://jobs.smartrecruiters.com/SRCO1/744000002"]["location"] == "Phoenix, AZ"  # country: null
    orc = by_company["Oracle Co"]
    assert orc[0]["url"] == "https://abcd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/25011541"
    # "United States" in Richardson, TX is dropped; a Texas job that's also in Tucson is kept
    assert [r["location"] for r in orc] == ["Phoenix, AZ, United States", "Austin, TX, United States; Tucson, AZ, US"]

    # myworkdaysite.com postings keep the tenant in their address (Onto Innovation)
    assert by_company["Workday Site Co"][0]["url"] == \
        "https://wd1.myworkdaysite.com/recruiting/wsco/WS_Careers/job/Phoenix-AZ/Field-Service-Engineer-1_R1"
    assert [(r["title"], r["location"], r["url"]) for r in by_company["AS Co"]] == [
        ("Field Service Engineer - Chandler", "Chandler, AZ", "https://asco.applicantstack.com/x/detail/a2ejxq3cpz4b")]
    assert sum("applicantstack" in str(r.url) for r in seen) == 1  # whole board, fetched once
    # iCIMS answers plain requests with HTTP 405: it's left for the browser
    assert "iCIMS Co" not in by_company and not any("icims" in str(r.url) for r in seen)
    assert {"company": "iCIMS Co", "kind": "icims", "config": "careers-icco"} in out["needs_browser"]
    assert {"company": "Paycom Co", "kind": "paycom", "config": "PAYCOMKEY"} in out["needs_browser"]
    assert {"company": "UKG Co", "kind": "ukg", "config": "https://recruiting2.ultipro.com/UKGCO/JobBoard/b0a4d/"} \
        in out["needs_browser"]
    assert not any("paycom" in str(r.url) for r in seen)

    assert out["browser_only"] == [{"company": "Browser Co", "careers_url": "https://careers.browserco.com"}]
    assert set(out["errors"]) == {"Broken Co", "Odd Lever Co"}  # each fails alone; the rest still return
    assert (out["errors"]["Broken Co"]
            == "SearchError: HTTP 404 from https://boards-api.greenhouse.io/v1/boards/broken/jobs")


def test_workday_area_without_matches_returns_nothing():
    # the site's location filter has nothing in Texas, so its "2 Locations" jobs aren't there either
    out = run_search(query="field service", names=["workday"], location="TX")
    assert out["results"] == [] and out["errors"] == {}


def test_workday_location_filter_outcomes():
    tx, az = location_terms("TX"), location_terms("AZ")
    assert _workday_location_facets(WD_FACETS, az) == {"locations": ["loc-chandler"]}
    assert _workday_location_facets(WD_FACETS, tx) == {}  # has places, none in the area
    # the state's own value over its cities, whose counts add up higher (a multi-site posting counted under each
    # town) and leave out the towns the plugin doesn't name (Banner's Workday, the review of Oct 15: 222 vs 192)
    banner = [{"facetParameter": "locationMainGroup", "descriptor": "Locations", "values": [
        {"facetParameter": "locationRegionStateProvince", "descriptor": "State", "values": [
            {"descriptor": "Arizona", "id": "state-az", "count": 222},
            {"descriptor": "Colorado", "id": "state-co", "count": 40}]},
        {"facetParameter": "locations", "descriptor": "City", "values": [
            {"descriptor": "Phoenix, AZ", "id": "loc-phx", "count": 150},
            {"descriptor": "Mesa, AZ", "id": "loc-mesa", "count": 100},
            {"descriptor": "Denver, CO", "id": "loc-den", "count": 40}]}]}]
    assert _workday_location_facets(banner, az) == {"locationRegionStateProvince": ["state-az"]}
    # (an area of cities alone asks for those cities, not the whole state)
    assert _workday_location_facets(banner, location_terms("Phoenix|Mesa")) == {"locations": ["loc-phx", "loc-mesa"]}
    for written in ("AZ", "US-AZ", "Arizona, United States", "United States - Arizona"):
        banner[0]["values"][0]["values"][0]["descriptor"] = written
        assert _workday_location_facets(banner, az) == {"locationRegionStateProvince": ["state-az"]}, written
    no_places = [{"facetParameter": "jobFamilyGroup", "descriptor": "Job Category",
                  "values": [{"descriptor": "Engineering", "id": "eng", "count": 9}]}]
    assert _workday_location_facets(no_places, tx) is None  # can't tell, so "N Locations" jobs stay


def test_a_workday_place_filter_that_finds_nothing_it_counted_is_read_around():
    """Brooks Automation's Workday (Oct 2026) counts one opening at "Remote - Arizona" in its own
    place filter, but asked for that place it answers none: the opening's first place is
    "Remote - US". Then the openings are read without the filter, and their places checked here."""
    calls = []
    base = "https://rbco.wd1.myworkdayjobs.com/wday/cxs/rbco/External"
    facets = [{"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locations", "values": [
        {"descriptor": "Remote - Arizona", "id": "loc-az", "count": 1},
        {"descriptor": "Fremont", "id": "loc-fremont", "count": 2}]}]}]

    def answer(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/jobs"):
            body = json.loads(request.content)
            calls.append(body["appliedFacets"])
            if body["appliedFacets"]:
                return httpx.Response(200, json={"total": 0, "jobPostings": [], "facets": facets})
            return httpx.Response(200, json={"total": 3, "facets": facets, "jobPostings": [
                {"title": "Senior Field Service Engineer (Phoenix, AZ Metro)",
                 "externalPath": "/job/Remote---US/SFSE_R7270", "locationsText": "2 Locations",
                 "bulletFields": ["R7270"]},
                {"title": "Field Service Engineer", "externalPath": "/job/Fremont/FSE_R1", "locationsText": "Fremont"},
                {"title": "Field Service Engineer", "externalPath": "/job/Fremont/FSE_R2",
                 "locationsText": "Fremont"}]})
        calls.append(url)  # (asserted below: an error here is taken for an unreadable posting)
        return httpx.Response(200, json={"jobPostingInfo": {"location": "Remote - US",
                                                            "additionalLocations": ["Remote - Arizona"]}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("field service", location="AZ", client=client, companies=[
                {"name": "RB Co", "search": {"workday": "https://rbco.wd1.myworkdayjobs.com/External"}}])
    out = asyncio.run(go())
    assert [(r["title"], r["location"]) for r in out["results"]] == [
        ("Senior Field Service Engineer (Phoenix, AZ Metro)", "Remote - Arizona; Remote - US")]
    assert calls == [{}, {"locations": ["loc-az"]}, f"{base}/job/Remote---US/SFSE_R7270"]
    # a place the filter counts nothing at finds nothing there: no reading around it
    facets[0]["values"][0]["values"][0]["count"] = 0
    calls.clear()
    config.site_facts_path().unlink(missing_ok=True)  # (else the week's kept answer is used)
    assert asyncio.run(go())["results"] == [] and calls == [{}, {"locations": ["loc-az"]}]


def test_a_posting_the_sites_own_area_filter_found_is_kept_however_the_site_names_its_place():
    """Banner Health's Workday (the review of Oct 15): asked for Arizona through the site's own location filter, it
    lists postings at "Banner Heart Hosp (6750 E Baywood Ave)", "Banner Thunderbird Med Ctr" and "Buckeye", and the
    desk's own location check dropped three of its first twenty as nowhere. A posting the site's filter found in the
    area is in it, whatever the site calls the place; and a bare Arizona town is a place the plugin knows now."""
    calls = []
    # (Banner's three ways of saying where, live: locationHierarchy2 the state; locationHierarchy1 bare towns, the
    # plugin's and others', whose counts add up higher; locations the facilities)
    facets = [{"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locationHierarchy2", "values": [{"descriptor": "Arizona", "id": "state-az", "count": 1033},
                                                             {"descriptor": "Colorado", "id": "state-co",
                                                              "count": 300}]},
        {"facetParameter": "locationHierarchy1", "values": [
            {"descriptor": "Phoenix", "id": "town-phx", "count": 600},
            {"descriptor": "Mesa", "id": "town-mesa", "count": 400},
            {"descriptor": "Buckeye", "id": "town-buckeye", "count": 150},
            {"descriptor": "Tucson", "id": "town-tucson", "count": 100},
            {"descriptor": "Ajo", "id": "town-ajo", "count": 5},
            {"descriptor": "Page", "id": "town-page", "count": 8}]},
        {"facetParameter": "locations", "values": [
            {"descriptor": "Banner Heart Hosp (6750 E Baywood Ave)", "id": "loc-heart", "count": 20},
            {"descriptor": "Banner Thunderbird Med Ctr", "id": "loc-tbird", "count": 30}]}]}]
    postings = [
        {"title": "Registered Nurse", "externalPath": "/job/Banner-Heart-Hosp/RN_R1",
         "locationsText": "Banner Heart Hosp (6750 E Baywood Ave)"},
        {"title": "HR Generalist", "externalPath": "/job/Banner-Thunderbird/HR_R2",
         "locationsText": "Banner Thunderbird Med Ctr"},
        {"title": "Recruiter", "externalPath": "/job/Page/REC_R3", "locationsText": "Page"},
        {"title": "Nurse Recruiter", "externalPath": "/job/USA/NR_R4", "locationsText": "United States of America"}]

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["appliedFacets"])
        return httpx.Response(200, json={"total": 3, "facets": facets, "jobPostings": postings})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("nurse", location="AZ", client=client, companies=[
                {"name": "Banner Health", "search": {"workday": "https://bannerhealth.wd1.myworkdayjobs.com/Banner"}}])

    out = asyncio.run(go())
    # (a place the plugin doesn't know, Page, is in the area by the site's filter; one the site says is only the
    # country is still noted for the person)
    assert sorted((r["title"], r["location"], r.get("notes")) for r in out["results"]) == [
        ("HR Generalist", "Banner Thunderbird Med Ctr", []),
        ("Nurse Recruiter", "United States of America",
         ["location given as 'United States of America'; check the posting"]),
        ("Recruiter", "Page", []), ("Registered Nurse", "Banner Heart Hosp (6750 E Baywood Ave)", [])], out
    assert calls == [{}, {"locationHierarchy2": ["state-az"]}], calls
    assert all(r["in_area"] is True for r in out["results"]), out  # (recommend() reads it: never held for its place)
    # (a bare town of the metro, or of the state, is a place the plugin knows; another state's stays out)
    az = location_terms("AZ")
    for town in ("Buckeye", "Tolleson", "Sun City", "Sun City West", "Prescott", "Flagstaff", "Litchfield Park"):
        assert location_matches(town, az) is True, town
    assert location_matches("Sun City, CA", az) is False and location_matches("Peoria, IL", az) is False


def test_a_bare_town_filter_at_a_national_employer_doesnt_vouch_for_the_area():
    """A Workday whose location values are bare towns ("Peoria": the review of 0.3.177) is filtered by them, but a
    town's name says nothing of its state, so a posting whose own words say "Peoria, IL" is still dropped."""
    calls = []
    facets = [{"facetParameter": "locations", "values": [{"descriptor": "Peoria", "id": "loc-peoria", "count": 2},
                                                          {"descriptor": "Dallas", "id": "loc-dallas", "count": 3}]}]
    postings = [{"title": "Technician", "externalPath": "/job/Peoria-IL/T_R1", "locationsText": "Peoria, IL"},
                {"title": "Technician II", "externalPath": "/job/Peoria-AZ/T_R2", "locationsText": "Peoria, AZ"}]

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["appliedFacets"])
        return httpx.Response(200, json={"total": 2, "facets": facets, "jobPostings": postings})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("technician", location="AZ", client=client, companies=[
                {"name": "National Co", "search": {"workday": "https://national.wd5.myworkdayjobs.com/Careers"}}])

    out = asyncio.run(go())
    assert [(r["title"], r["location"]) for r in out["results"]] == [("Technician II", "Peoria, AZ")], out
    assert calls == [{}, {"locations": ["loc-peoria"]}] and "in_area" not in out["results"][0], (calls, out)


def test_company_filter_and_anywhere():
    out = run_search(query="field service", names=["lever co"], location=None)
    assert {r["company"] for r in out["results"]} == {"Lever Co"}
    assert len(out["results"]) == 2  # no location filter


def test_posting_apis():
    def posting_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://api.smartrecruiters.com/v1/companies/ASML1/postings/744000001":
            return httpx.Response(200, json={
                "name": "Regional Lead - Installs", "company": {"name": "ASML"}, "refNumber": "REF1",
                "location": {"city": "Chandler", "region": "AZ", "country": "us"},
                "releasedDate": "2026-09-30T10:00:00Z",
                "applyUrl": "https://jobs.smartrecruiters.com/oneclick-ui/company/ASML1/publication/x",
                "typeOfEmployment": {"label": "Full-time"},
                "jobAd": {"sections": {"jobDescription": {"title": "Job Description",
                                                          "text": "<p>Lead EUV installs.</p>"},
                                       "qualifications": {"title": "Qualifications",
                                                          "text": "<ul><li>5 years</li></ul>"}}}})
        if url.startswith("https://hctz.fa.us2.oraclecloud.com/hcmRestApi/resources/latest/"
                          "recruitingCEJobRequisitionDetails"):
            assert "finder=ById;Id=%222506217%22,siteNumber=CX_1001" in url
            return httpx.Response(200, json={"items": [{
                "Id": "2506217", "Title": "Equipment Technician", "PrimaryLocation": "Phoenix, AZ, United States",
                "ExternalDescriptionStr": "<p>Maintain probers.</p>",
                "ExternalQualificationsStr": "<ul><li>AAS</li></ul>", "ExternalPostedStartDate": "2026-09-30"}]})
        if url == "https://careers.example-semi.com/en/sites/CX_1001/job/2506217":  # the company's own address
            return httpx.Response(200, text='<html><head><link rel="preconnect" '
                                            'href="https://hctz.fa.us2.oraclecloud.com"></head>'
                                            '<body><div id="app"></div></body></html>')
        if url.startswith("https://api.lever.co/v0/postings/leverco/0b1c2d3e-0000-1111-2222-333344445555"):
            return httpx.Response(200,
                                  json={"text": "Field Service Engineer", "categories": {"location": "Phoenix, AZ"},
                                         "descriptionPlain": "Service our tools in the field.",
                                         "lists": [{"text": "Requirements", "content": "<li>3 years</li>"}],
                                         "additionalPlain": "This role requires U.S. citizenship (ITAR)."})
        if url.startswith("https://boards-api.greenhouse.io/v1/boards/asm/jobs/4885531101"):
            return httpx.Response(200, json={"title": "Digital Solutions Engineer", "company_name": "ASM",
                                              "absolute_url": "https://www.asm.com/open-vacancies/?gh_jid=4885531101",
                                              "location": {"name": "US > Arizona > Phoenix"},
                                              "content": "&lt;p&gt;Hi&lt;/p&gt;"})
        raise AssertionError(url)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(posting_handler)) as client:
            sr = await fetch_posting("https://jobs.smartrecruiters.com/ASML1/744000001-regional-lead", client=client)
            gh = await fetch_posting("https://job-boards.greenhouse.io/asm/jobs/4885531101", client=client)
            orc = await fetch_posting(
                "https://hctz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/2506217",
                client=client)
            # a company's own address for its Oracle site: the API call goes to where it points
            own = await fetch_posting("https://careers.example-semi.com/en/sites/CX_1001/job/2506217", client=client)
            lever = await fetch_posting("https://jobs.lever.co/leverco/0b1c2d3e-0000-1111-2222-333344445555",
                                        client=client)
            return sr, gh, orc, own, lever

    sr, gh, orc, own, lever = asyncio.run(go())
    assert own.parse_method == "oracle-api" and own.title == "Equipment Technician" and own.ats == "oracle_hcm"
    assert "U.S. citizenship (ITAR)" in lever.description and "- 3 years" in lever.description
    assert orc.parse_method == "oracle-api" and orc.title == "Equipment Technician"
    assert "Maintain probers." in orc.description and "- AAS" in orc.description and orc.ats == "oracle_hcm"
    assert sr.parse_method == "smartrecruiters-api" and sr.company == "ASML" and sr.location == "Chandler, AZ, US"
    assert "Lead EUV installs." in sr.description and "- 5 years" in sr.description
    assert sr.ats == "smartrecruiters"
    # the hosted Greenhouse page always has the form, unlike the employer's embedding page
    assert gh.apply_url == "https://job-boards.greenhouse.io/asm/jobs/4885531101"


def test_tool_marks_tracked_jobs(srv, monkeypatch):
    import job_apply.server as server

    async def fake(query, names, location, limit, **kw):
        return {"results": [{"company": "Lever Co", "title": "FSE", "url": "https://jobs.lever.co/leverco/abc"}],
                "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    srv.add_job(url="https://jobs.lever.co/leverco/abc", title="FSE", company="Lever Co")
    out = asyncio.run(server.search_company_jobs("field service"))
    assert out["count"] == 1 and out["results"][0]["tracked"]["status"] == "saved"


def test_min_pay_leaves_out_only_openings_whose_listed_pay_is_below_it(srv, monkeypatch):
    """The design of Oct 18, F1: search_company_jobs(min_pay=) and list_jobs(min_pay=) leave out a job whose pay is
    listed (the list's, or its job's in the tracker) and tops out below the floor; one that doesn't list it stays."""
    import job_apply.server as server

    asked = {}

    async def fake(query, names, location, limit, **kw):
        asked.update(kw)
        return {"results": [
            {"company": "Lever Co", "title": "FSE", "url": "https://jobs.lever.co/leverco/low", "pay_min": 18,
             "pay_max": 20, "pay_period": "hour", "pay_source": "text", "pay_sure": True},
            # (the second review) read from the text, not its pay line: never left out for it
            {"company": "Lever Co", "title": "FSE 4", "url": "https://jobs.lever.co/leverco/guess", "pay_min": 18,
             "pay_max": 20, "pay_period": "hour", "pay_source": "text", "pay_sure": False},
            {"company": "Lever Co", "title": "FSE 2", "url": "https://jobs.lever.co/leverco/unsaid"},
            {"company": "Lever Co", "title": "FSE 3", "url": "https://jobs.lever.co/leverco/tracked"}],
            "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    srv.add_job(url="https://jobs.lever.co/leverco/tracked", title="FSE 3", company="Lever Co",
                salary="$80,000 - $95,000 a year")
    out = asyncio.run(server.search_company_jobs("field service", min_pay=60000, posted_within_days=14))
    assert asked["posted_within_days"] == 14
    assert [r["url"].rsplit("/", 1)[1] for r in out["results"]] == ["guess", "unsaid", "tracked"]
    assert out["below_min_pay"] == 1 and out["results"][2]["pay"] == "$80k–$95k/yr" and "pay" not in out["results"][1]
    assert len(asyncio.run(server.search_company_jobs("field service"))["results"]) == 4
    srv.add_job(url="https://careers.example.com/job/9", title="Tech", company="Example Fab", salary="$17 an hour")
    srv.add_job(url="https://careers.example.com/job/10", title="Tech 2", company="Example Fab")
    jobs = srv.list_jobs(min_pay=60000)["jobs"]
    assert sorted(j["title"] for j in jobs) == ["FSE 3", "Tech 2"]
    assert [j.get("pay") for j in jobs if j["title"] == "FSE 3"] == ["$80k–$95k/yr"]
    assert len(srv.list_jobs()["jobs"]) == 3
    # (the review) up to `limit` jobs that meet it, the floor applied first; and what isn't a floor or a number of
    # days is refused in plain words
    for n in range(4):
        srv.add_job(url=f"https://careers.example.com/job/low{n}", title=f"Low {n}", company="Example Fab",
                    salary="$15 an hour")
    assert sorted(j["title"] for j in srv.list_jobs(min_pay=60000, limit=2)["jobs"]) == ["FSE 3", "Tech 2"]
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="min_pay is dollars a year"):
        srv.list_jobs(min_pay=-1)
    with pytest.raises(ToolError, match="min_pay is dollars a year"):  # (over the desk's own limit too)
        srv.list_jobs(min_pay=20_000_000)
    with pytest.raises(ToolError, match="min_pay is dollars a year"):
        asyncio.run(server.search_company_jobs("field service", min_pay=-5))
    with pytest.raises(ToolError, match="posted_within_days is a number of days"):
        asyncio.run(server.search_company_jobs("field service", posted_within_days=0))


def test_tool_falls_back_to_browser_for_eightfold(srv, monkeypatch):
    import job_apply.server as server

    async def fake(query, names, location, limit, **kw):
        return {"results": [],
                "errors": {"Lam Research": "SearchError: HTTP 403 from https://careers.lamresearch.com/api"},
                "browser_only": []}

    pages = []

    async def capture(url, part):
        pages.append((url, part))
        return {"count": 2, "positions": [
            {"id": 1, "name": "Field Service Engineer 2", "locations": ["Chandler, AZ, US"],
             "canonicalPositionUrl": "https://careers.lamresearch.com/careers/job/1"},
            {"id": 2, "name": "Payroll Specialist", "locations": ["Chandler, AZ, US"]}]}

    monkeypatch.setattr(server, "search_companies", fake)
    monkeypatch.setattr(server.browser, "capture_json", capture)
    out = asyncio.run(server.search_company_jobs("field service", location="AZ"))
    assert out["errors"] == {}
    # ranked, not filtered: Eightfold's own relevance already chose these
    assert [(r["title"], r["title_match"]) for r in out["results"]] == \
        [("Field Service Engineer 2", True), ("Payroll Specialist", False)]
    assert pages == [("https://careers.lamresearch.com/careers?query=field+service&domain=lamresearch.com"
                      "&location=Arizona%2C+United+States", "/api/pcsx/search")]


def test_parse_eightfold_shapes():
    from job_apply.search import parse_eightfold

    v2 = {"count": 1, "positions": [{"id": 7, "name": "FSE", "locations": ["Chandler, AZ"],
                                     "canonicalPositionUrl": "https://c.x.com/careers/job/7"}]}
    pcsx = {"data": {"count": 1, "positions": [{"id": 8, "name": "FSE 2", "locations": [{"name": "Phoenix, AZ"}],
                                                "positionUrl": "/careers/job/8"}]}}
    assert [(x.title, x.url, x.location) for x in parse_eightfold(v2, "c.x.com")] == \
        [("FSE", "https://c.x.com/careers/job/7", "Chandler, AZ")]
    assert [(x.title, x.url, x.location) for x in parse_eightfold(pcsx, "c.x.com")] == \
        [("FSE 2", "https://c.x.com/careers/job/8", "Phoenix, AZ")]
    assert parse_eightfold({"unexpected": True}, "c.x.com") == []


def test_passing_server_errors_are_retried_and_one_failure_keeps_the_rest(monkeypatch):
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    tries: list[str] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        tries.append(body["searchText"])
        if not body["searchText"]:  # (the filter counts too many to read whole: asked by title)
            answer = workday(body).json()
            if "total" in answer:
                answer["total"] = 1000
            return httpx.Response(200, json=answer)
        if body["searchText"] == "customer engineer":
            return httpx.Response(502)  # down for this wording the whole time
        if tries.count("field service") == 1:
            return httpx.Response(503)  # a hiccup on the very first request
        return workday(body)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(flaky)) as client:
            return await search_companies("field service | customer engineer", location="AZ", client=client,
                                          companies=[COMPANIES[0]])
    out = asyncio.run(go())
    assert len(out["results"]) == 20 and all(r["location"] == "Chandler, AZ" for r in out["results"])
    assert tries.count("customer engineer") == 3
    assert out["errors"]["Workday Co"].startswith("SearchError: HTTP 502")
    assert "1 of 2 searches failed" in out["errors"]["Workday Co"]


def waits_recorded(monkeypatch) -> list[float]:
    """The seconds the searches sleep, recorded (and not slept)."""
    waits: list[float] = []
    real = asyncio.sleep
    now = [time.monotonic()]

    async def sleep(seconds, *a, **kw):
        # (the searches' clock moves by what they sleep; a Workday data centre's short pause between two requests,
        # after it has refused one, is not a wait to try again; nor is it one by a float's rounding, which a machine up
        # for days gets from its large monotonic clock: 0.010000000000218279)
        if seconds > search_module.WORKDAY_PAUSE + 1e-6:
            waits.append(seconds)
        now[0] += seconds
        await real(0)
    monkeypatch.setattr(search_module.asyncio, "sleep", sleep)
    monkeypatch.setattr(search_module, "_now", lambda: now[0])
    return waits


@pytest.mark.parametrize("asked", ["3", "date"])
def test_a_site_that_asks_to_be_left_a_while_is_tried_again_after_that_while(monkeypatch, asked):
    """A 429 with a Retry-After is tried again when the site says (seconds or an HTTP date),
    not after the usual second, which only asks it again too soon."""
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone
    waits = waits_recorded(monkeypatch)
    tries = []

    def busy(request: httpx.Request) -> httpx.Response:
        tries.append(1)
        if len(tries) == 1:
            after = ("3" if asked == "3"
                     else format_datetime(datetime.now(timezone.utc) + timedelta(seconds=4), usegmt=True))
            return httpx.Response(429, headers={"Retry-After": after})
        return workday(json.loads(request.content))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(busy)) as client:
            return await search_companies("field service", location=None, client=client, companies=[COMPANIES[0]])
    out = asyncio.run(go())
    assert out["errors"] == {} and out["results"]
    assert 2 <= waits[0] <= 4  # (an HTTP date names whole seconds)
    # (the date is read against the clock twice, for the try's wait and the data centre's rest: on a busy machine what
    # lies between the two is waited too)
    assert sum(waits[1:]) < 1


def test_a_site_that_asks_to_be_left_longer_than_a_search_waits_isnt_asked_again(monkeypatch):
    waits = waits_recorded(monkeypatch)
    tries = []

    def busy(request: httpx.Request) -> httpx.Response:
        tries.append(1)
        return httpx.Response(429, headers={"Retry-After": "3600"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(busy)) as client:
            return await search_companies("field service", location=None, client=client, companies=[COMPANIES[0]])
    out = asyncio.run(go())
    assert len(tries) == 1 and waits == []
    assert out["errors"]["Workday Co"] == ("SearchError: HTTP 429 from https://wdco.wd1.myworkdayjobs.com/wday/cxs/wdco"
                                           "/External/jobs (it asks to be left 3600 s before the next try)")


def test_a_site_that_doesnt_answer_isnt_asked_its_other_wordings(monkeypatch):
    """A site that doesn't answer at all (refused, or timed out twice) won't answer the next
    wording either: its other wordings would each wait as long again."""
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    asked = []

    def down(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body["searchText"])
        if body["searchText"] == "field service":
            return workday(body)
        raise httpx.ConnectTimeout("timed out")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as client:
            return await search_companies("field service | customer engineer | service technician | equipment engineer",
                                          location=None, client=client, companies=[COMPANIES[0]])
    out = asyncio.run(go())
    assert asked.count("customer engineer") == 2  # a connection that fails is tried twice
    assert "service technician" not in asked and "equipment engineer" not in asked
    assert out["errors"]["Workday Co"] == ("ConnectTimeout: timed out (the site didn't answer, so its other 2 searches "
                                           "weren't tried; the earlier ones' results are listed)")
    assert len(out["results"]) == 20  # the first wording's


def test_a_wording_that_timed_out_reading_doesnt_stop_the_others(monkeypatch):
    """A read that timed out (a heavy wording, one bad answer) is no site gone: the next wordings are still asked, and
    the error said is the one that stopped the site when it does stop answering (the review of 0.3.190)."""
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    asked = []

    def flaky(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body["searchText"])
        if body["searchText"] == "customer engineer":
            raise httpx.ReadTimeout("timed out")
        if body["searchText"] == "service technician":
            return httpx.Response(502)
        if body["searchText"] == "equipment engineer":
            raise httpx.ConnectError("refused")
        return workday(body)

    async def go(query):
        async with httpx.AsyncClient(transport=httpx.MockTransport(flaky)) as client:
            return await search_companies(query, location=None, client=client, companies=[COMPANIES[0]])
    out = asyncio.run(go("customer engineer | field service"))
    assert "field service" in asked and len(out["results"]) == 20
    assert out["errors"]["Workday Co"].startswith("ReadTimeout: timed out (1 of 2 searches failed")
    out = asyncio.run(go("service technician | equipment engineer | field service"))
    assert out["errors"]["Workday Co"] == ("ConnectError: refused (the site didn't answer, so its other 1 search "
                                           "wasn't tried)")


def test_a_retry_after_of_no_number_is_no_wait_asked():
    from job_apply.search import _retry_after
    for value in ("inf", "-inf", "nan", "1e400", "soon"):
        assert _retry_after(httpx.Response(429, headers={"Retry-After": value})) is None, value
    assert _retry_after(httpx.Response(429, headers={"Retry-After": "-5"})) == 0.0


def test_an_employers_searches_stop_at_their_time_limit_and_keep_what_they_found(monkeypatch):
    """One employer's site answering slowly holds up nothing past its time limit (the find-jobs
    search and the nightly wait on every employer): its searches stop, what they found by then is
    listed, and the time it took is said."""
    monkeypatch.setattr(search_module, "EMPLOYER_SECONDS", 0.5)

    async def slow(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["searchText"] == "customer engineer":
            await asyncio.sleep(5)  # (a site that answers in the end, past any wait worth making)
        return workday(body)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
            return await search_companies("field service | customer engineer", location=None, client=client,
                                          companies=[COMPANIES[0]])
    started = time.monotonic()
    out = asyncio.run(go())
    assert time.monotonic() - started < 3
    assert out["errors"]["Workday Co"] == ("its searches took over 0.5 s, so they were stopped; "
                                           "the results found by then are listed")
    assert len(out["results"]) == 20  # the first wording's


def test_postings_read_for_their_place_are_read_on_one_client(monkeypatch):
    """Edwards' postings without a state (up to 30 a search) and Amkor's matches are read on one
    HTTP client, not a client (and its connection setup) each."""
    from job_apply.search import Listing, rmk_places, sfclassic_search
    made = []

    class Counted(httpx.AsyncClient):
        def __init__(self, *a, **kw):
            made.append(1)
            kw["transport"] = httpx.MockTransport(lambda r: httpx.Response(
                200, text=edwards_posting("Field Service Engineer", "Service", "", "Phoenix AZ", "United States")))
            super().__init__(*a, **kw)
    monkeypatch.setattr(search_module.httpx, "AsyncClient", Counted)
    listings = [Listing(company="", title="FSE", url=f"https://jobs.example.com/job/{n}") for n in range(5)]
    asyncio.run(rmk_places(listings))
    assert len(made) == 1 and {x.location for x in listings} == {"Phoenix, AZ"}

    made.clear()

    async def pages_of(url, row_selector, per_page=None, next_button=None, max_pages=5):
        return [sfc_page([SFC_ROW.format(req=str(29110 + n), title="Field Service Engineer", posted="10/01/2026")
                          for n in range(4)])]
    found: list[Listing] = []
    asyncio.run(sfclassic_search(pages_of, {"site": "https://career8.successfactors.com", "company": "amkor"},
                                 "field service", found))
    assert len(found) == 4 and len(made) == 1


# The shape of asml.com's Sitecore Discover answer (live probe, Oct 2026; descriptions trimmed).
ASML_ANSWER = {"widgets": [{"rfk_id": "asml_job_search", "type": "content_grid", "content": [
    {"description": "<p>Install and repair EUV systems.</p>", "id": "J-00327683", "job_city": "Hefei",
     "job_country": "China", "job_date_posted": "2025-09-25T00:00:00", "job_degrees": ["Bachelor", "Master"],
     "job_id": "J-00327683", "job_location": "Hefei, China", "job_state": "AH", "job_teams": ["Customer Support"],
     "job_type": "Fix", "name": "Field Service Engineer", "type": "job_detail_page",
     "url": "https://www.asml.com/en/careers/find-your-job/field-service-engineer-j00327683"},
    {"id": "J-00329630", "job_city": "Phoenix", "job_country": "US", "job_date_posted": "2026-09-14T00:00:00",
     "job_id": "J-00329630", "job_location": "Phoenix, AZ, US", "job_state": "AZ", "job_type": "Fix",
     "name": "Field Service Engineer - EUV", "type": "job_detail_page",
     "url": "https://www.asml.com/en/careers/find-your-job/field-service-engineer-euv-j00329630"},
    {"name": "Life at ASML", "type": "article", "url": "https://www.asml.com/en/careers/life"},
]}]}


def test_asml_sitecore_answer_and_request():
    from job_apply.search import parse_sitecore, sitecore_page_url, sitecore_rewrite, sitecore_wants

    jobs = parse_sitecore(ASML_ANSWER)
    assert [(j.title, j.location, j.posted, j.external_id) for j in jobs] == [
        ("Field Service Engineer", "Hefei, China", "2025-09-25", "J-00327683"),
        ("Field Service Engineer - EUV", "Phoenix, AZ, US", "2026-09-14", "J-00329630"),
    ]  # the article isn't a job
    facets_only = {"widget": {"items": [{"rfk_id": "asml_job_search",
                                         "search": {"limit": 25, "facet": {"all": True}}}]}}
    keyword = {"widget": {"items": [{"rfk_id": "asml_job_search", "search": {
        "limit": 25, "offset": 0, "query": {"keyphrase": "field service", "operator": "and"}}}]}}
    assert not sitecore_wants(facets_only) and sitecore_wants(keyword)
    assert sitecore_rewrite(facets_only) is None  # left alone
    assert sitecore_rewrite(keyword)["widget"]["items"][0]["search"]["limit"] == 100
    assert (sitecore_page_url({"url": "https://www.asml.com/en/careers/find-your-job?query={query}"}, "field service")
            == "https://www.asml.com/en/careers/find-your-job?query=field%20service")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_companies("field service", client=client, location="AZ", companies=[
                {"name": "ASML", "search": {"sitecore": {"url": "https://www.asml.com/f?query={query}"}}}])
    out = asyncio.run(go())
    assert out["results"] == [] and out["needs_browser"] == [
        {"company": "ASML", "kind": "sitecore", "config": {"url": "https://www.asml.com/f?query={query}"}}]


def captured(srv, monkeypatch, answer, body=None) -> list[SimpleNamespace]:
    """The browser's capture_json as a board's search calls it, short of a browser: each call is noted (its url,
    url_part, want, rewrite and rewrite_url, and `sent`: the page's own call `body` as its rewrite makes it, when a
    body is given), and `answer` comes back."""
    calls: list[SimpleNamespace] = []

    async def fake_capture(url, url_part, timeout=25000, want=None, rewrite=None, rewrite_url=None):
        sent = rewrite(json.loads(json.dumps(body))) if body is not None else None
        calls.append(SimpleNamespace(url=url, url_part=url_part, want=want, rewrite=rewrite, rewrite_url=rewrite_url,
                                     sent=sent))
        return answer

    monkeypatch.setattr(srv.browser, "capture_json", fake_capture)
    return calls


def test_search_tool_runs_asml_in_the_browser(srv, monkeypatch):
    calls = captured(srv, monkeypatch, ASML_ANSWER)
    monkeypatch.setattr(srv, "load_companies", lambda: [
        {"name": "ASML",
         "search": {"sitecore": {"url": "https://www.asml.com/en/careers/find-your-job?query={query}"}}}])
    out = asyncio.run(srv.search_company_jobs("field service | customer engineer", companies=["ASML"], location="AZ"))
    assert [r["title"] for r in out["results"]] == ["Field Service Engineer - EUV"]  # Hefei is filtered out
    assert out["results"][0]["company"] == "ASML" and "needs_browser" not in out
    assert [c.url for c in calls] == ["https://www.asml.com/en/careers/find-your-job?query=field%20service",
                                      "https://www.asml.com/en/careers/find-your-job?query=customer%20engineer"]
    assert all(c.url_part == "/discover/v2/" and c.want is not None and c.rewrite is not None for c in calls)


def test_sitecore_search_pages_through_results():
    from job_apply.search import Listing, sitecore_search, sitecore_total

    page_body = {"widget": {"items": [{"rfk_id": "asml_job_search", "search": {
        "limit": 25, "offset": 0, "query": {"keyphrase": "field service"}}}]}}
    offsets = []

    def answer(start, count, total):
        return {"widgets": [{"rfk_id": "asml_job_search", "total_item": total, "content": [
            {"name": f"Field Service Engineer {i}", "type": "job_detail_page", "job_location": "Phoenix, AZ, US",
             "url": f"https://www.asml.com/en/careers/find-your-job/fse-{i}"} for i in range(start, start + count)]}]}

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        sent = rewrite(json.loads(json.dumps(page_body)))  # what the page's own request becomes
        offsets.append(sent["widget"]["items"][0]["search"]["offset"])
        assert sent["widget"]["items"][0]["search"]["limit"] == 100
        start = offsets[-1]
        if start >= 200:
            raise AssertionError("asked past the end")
        return answer(start, min(100, 150 - start), 150)

    found: list[Listing] = []
    asyncio.run(sitecore_search(capture, {"url": "https://www.asml.com/f?query={query}"}, "field service", found))
    assert offsets == [0, 100] and len(found) == 150 and sitecore_total(answer(0, 1, 150)) == 150

    async def broken_second_page(url, url_part, timeout=25000, want=None, rewrite=None):
        offset = rewrite(json.loads(json.dumps(page_body)))["widget"]["items"][0]["search"]["offset"]
        if offset:
            raise TimeoutError("page 2 never answered")
        return answer(0, 100, 150)

    kept: list[Listing] = []
    with pytest.raises(TimeoutError):
        asyncio.run(sitecore_search(broken_second_page, {"url": "https://www.asml.com/f?query={query}"}, "x", kept))
    assert len(kept) == 100  # the first page survives the failure

    no_total = {"widgets": [{"content": answer(0, 3, 3)["widgets"][0]["content"]}]}
    calls = []

    async def short(url, url_part, timeout=25000, want=None, rewrite=None):
        calls.append(url)
        return no_total
    asyncio.run(sitecore_search(short, {"url": "https://www.asml.com/f?query={query}"}, "x", []))
    assert len(calls) == 1  # fewer than a full page: that was all of them


def test_icims_board_is_read_in_the_browser(srv, monkeypatch):
    """Daifuku's portal turns away plain requests; its search page is read in a background
    tab, where the openings sit inside the portal's frame."""
    from job_apply.search import icims_page_url

    pages = []

    async def fake_frames_html(url, inner=None):
        pages.append((url, inner))
        return ['<html><body><iframe id="icims_content_iframe"></iframe></body></html>', ICIMS_PAGE]

    monkeypatch.setattr(srv.browser, "frames_html", fake_frames_html)
    out = asyncio.run(srv.search_company_jobs("field service", companies=["Daifuku"], location="AZ"))
    assert [(r["title"], r["location"], r["posted"], r["url"]) for r in out["results"]] == [
        ("Field Service Engineer 1", "US-AZ-Chandler", "2026-09-24",
         "https://careers-icco.icims.com/jobs/19224/field-service-engineer-1/job")]  # Novi, MI left out
    # the portal's own Arizona filter, and read once its openings' frame is in
    assert pages == [(icims_page_url("careers-daifuku-america", "field service", state="AZ"), "#icims_content_iframe")]
    assert pages[0][0] == ("https://careers-daifuku-america.icims.com/jobs/search?ss=1&searchKeyword=field+service"
                           "&in_iframe=1&searchLocation=-12784-")
    assert not out["errors"]
    pages.clear()
    asyncio.run(srv.search_company_jobs("field service", companies=["Daifuku"], location=None))
    assert pages == [("https://careers-daifuku-america.icims.com/jobs/search?ss=1&searchKeyword=field+service"
                      "&in_iframe=1", "#icims_content_iframe")]  # anywhere: no filter


def test_an_icims_search_is_filtered_to_one_state_only():
    """A national portal's Arizona openings are a page or two with the portal's own state filter
    (Aerotek's recruiter openings: 3 on one page, not 6 pages of 20, live). Places in several
    states, or a place that could be remote, aren't filtered: the filter would drop some."""
    from job_apply.search import icims_page_url, icims_state, location_terms

    assert icims_state(location_terms("AZ")) == icims_state(location_terms("Arizona")) == "AZ"
    assert icims_state(location_terms("Phoenix|Chandler")) == "AZ"  # Arizona's cities
    assert icims_state(location_terms("Tempe, AZ 85281")) == "AZ"
    assert icims_state(location_terms("Austin, TX")) == "TX"
    assert icims_state(location_terms("IN")) == "IN"  # "in" and "or" are broad words too, but here states
    assert icims_state(location_terms("Portland, OR")) == "OR"
    for anywhere in (None, "", "AZ|TX", "Phoenix|Remote", "Remote", "United States", "Phoenix|Austin"):
        assert icims_state(location_terms(anywhere)) is None, anywhere
    assert "searchLocation=-12827-" in icims_page_url("careers-x", "recruiter", 2, "TX")
    assert "searchLocation" not in icims_page_url("careers-x", "recruiter", 0, None)


def test_a_board_that_is_down_is_said_to_be_down(srv, monkeypatch):
    """Daifuku's iCIMS board answered HTTP 521 (live, Oct 2026): no openings would be wrong."""
    from job_apply.browser import SiteDown

    async def down(url, inner=None):
        raise SiteDown("careers-daifuku-america.icims.com is down right now (HTTP 521); try again later")

    monkeypatch.setattr(srv.browser, "frames_html", down)
    out = asyncio.run(srv.search_company_jobs("field service", companies=["Daifuku"], location="AZ"))
    assert out["results"] == []
    assert out["errors"] == {"Daifuku America": "careers-daifuku-america.icims.com is down right now (HTTP 521); "
                                                "try again later"}


# Ebara's Paycom board: the page's own search call (10 at a time) and its answer
PAYCOM_PAGE_BODY = {"skip": 0, "take": 10, "filtersForQuery": {
    "distanceFrom": 0, "workEnvironments": [], "positionTypes": [], "educationLevels": [], "categories": [],
    "travelTypes": [], "shiftTypes": [], "otherFilters": [], "keywordSearchText": "", "location": "", "sortOption": ""}}


def paycom_answer(previews, total=None):
    return {"jobPostingPreviews": previews, "jobPostingPreviewsCount": len(previews) if total is None else total}


def paycom_job(job_id, title, where, remote=""):
    return {"jobId": job_id, "jobTitle": title, "positionType": "Full Time", "remoteType": remote,
            "locations": where, "description": "POSITION SUMMARY\r\nUnder direct supervision, ...",
            "postedOn": "", "isHotJob": False}


def test_paycom_board_is_read_in_the_browser(srv, monkeypatch):
    """Ebara's Paycom API wants the session its career page sets up, so the page makes the
    call, asked for the whole board, and titles are matched here."""
    calls = captured(srv, monkeypatch, paycom_answer([
        paycom_job(389200, "Desktop System Specialist  (32906)", "Phoenix, AZ - Phoenix, AZ"),
        paycom_job(401000, "Field Service Associate II  (Semiconductor)  (33300)", "Chandler, AZ - Chandler, AZ 85226"),
        paycom_job(389228, "Field Service Associate II  (Semiconductor)  (32907)", "Sherman, TX - Sherman, TX 75092"),
        paycom_job(401001, "Field Service Technician I-III (33301)", "Phoenix, AZ - Phoenix, AZ", remote="Hybrid"),
    ]), body=PAYCOM_PAGE_BODY)
    out = asyncio.run(srv.search_company_jobs("field service | customer engineer", companies=["Ebara"], location="AZ"))
    base = "https://www.paycomonline.net/v4/ats/web.php/portal/95CACB007211B4A999FBE2ED52E7762E"
    assert [(r["title"], r["location"], r["url"], r["external_id"], r["ats"]) for r in out["results"]] == [
        ("Field Service Associate II (Semiconductor)", "Chandler, AZ 85226", f"{base}/jobs/401000", "33300", "paycom"),
        ("Field Service Technician I-III", "Phoenix, AZ", f"{base}/jobs/401001", "33301", "paycom"),
    ]  # the Texas opening and the desktop job are left out
    # (the design of Oct 18, F3) Paycom's remoteType is where it's done, no longer a note (a note is a concern)
    assert (out["results"][1]["workplace"], out["results"][1]["workplace_source"]) == ("hybrid", "structured")
    assert out["results"][1]["notes"] == [] and "workplace" not in out["results"][0]
    assert [(c.url, c.url_part, c.sent["skip"], c.sent["take"]) for c in calls] == [
        (f"{base}/career-page", "/job-posting-previews/search", 0, 100)]  # whole board, one tab
    # the rest of the page's call kept
    assert all(c.sent["filtersForQuery"] == PAYCOM_PAGE_BODY["filtersForQuery"] for c in calls)
    assert not out["errors"] and out["results"][0]["company"] == "Ebara Technologies"


def test_paycom_search_pages_through_a_big_board():
    from job_apply.search import Listing, paycom_rewrite, paycom_search

    skips = []

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        sent = rewrite(json.loads(json.dumps(PAYCOM_PAGE_BODY)))
        skips.append(sent["skip"])
        start = sent["skip"]
        return paycom_answer([paycom_job(i, f"Field Service Engineer ({i})", "Chandler, AZ - Chandler, AZ")
                              for i in range(start + 1, min(start + 100, 150) + 1)], total=150)

    found: list[Listing] = []
    asyncio.run(paycom_search(capture, "KEY", "field service", found))
    assert skips == [0, 100] and len(found) == 150
    assert paycom_rewrite({"widgets": []}) is None and paycom_rewrite(None) is None  # some other call: left alone

    calls = []

    async def odd(url, url_part, timeout=25000, want=None, rewrite=None):
        calls.append(url)
        return {"unexpected": True}
    asyncio.run(paycom_search(odd, "KEY", "field service", []))
    assert calls == ["https://www.paycomonline.net/v4/ats/web.php/portal/KEY/career-page"]  # nothing more to ask for


def test_workday_entries_that_arent_postings_are_left_out():
    """Analog Devices' answer had an entry with no title or address, which became a listing
    for the board itself and sent the desk paging through its job list."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"total": 2, "jobPostings": [
            {"title": "", "locationsText": "", "postedOn": "", "bulletFields": []},
            {"title": "Field Service Engineer", "externalPath": "/job/Chandler-AZ/FSE_R1",
             "locationsText": "Chandler, AZ", "postedOn": "Posted Today", "bulletFields": ["R1"]}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_module._workday(client, "https://adco.wd1.myworkdayjobs.com/External", "field service",
                                                20, [])
    found = asyncio.run(go())
    assert [(x.title, x.url) for x in found] == [
        ("Field Service Engineer", "https://adco.wd1.myworkdayjobs.com/External/job/Chandler-AZ/FSE_R1")]


def workday_multi_site(filters: bool, query: str = "field service"):
    """A Workday site whose postings include multi-site ones, listed as "7 Locations"; each
    posting's own call names its places. With filters, the site's location filter has an
    Arizona value (and the search uses it); without, the site has no location filter."""
    places = {
        "FSE_R1": ["Austin, TX", "Phoenix, AZ", "Hillsboro, OR", "Phoenix, AZ"],
        "FSE_R2": ["Austin, TX", "Hillsboro, OR"],
        "FSS_R5": ["Tempe, AZ"],
    }
    postings = [("Field Service Engineer", "/job/Austin-TX/FSE_R1", "7 Locations"),
                ("Field Service Engineer II", "/job/Austin-TX/FSE_R2", "2 Locations"),
                ("Field Service Technician", "/job/Chandler-AZ/FST_R3", "Chandler, AZ"),
                ("Field Service Engineer III", "/job/Phoenix-AZ/FSE_R4", "3 Locations"),  # its call fails
                ("Field Service Specialist", "/job/FSS_R5", "")]
    calls: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if url == "https://mco.wd1.myworkdayjobs.com/wday/cxs/mco/External/jobs":
            body = json.loads(request.content)
            out = {"total": len(postings), "jobPostings": [
                {"title": t, "externalPath": path, "locationsText": where, "postedOn": "Posted Today",
                 "bulletFields": [path.rsplit("_", 1)[-1]]} for t, path, where in postings]}
            if filters and not body["appliedFacets"]:
                out["facets"] = [{"facetParameter": "locations", "descriptor": "Locations", "values": [
                    {"descriptor": "Phoenix, AZ", "id": "loc-phx", "count": 4},
                    {"descriptor": "Austin, TX", "id": "loc-aus", "count": 2}]}]
            return httpx.Response(200, json=out)
        job = url.rsplit("/", 1)[-1]
        if url.startswith("https://mco.wd1.myworkdayjobs.com/wday/cxs/mco/External/job/") and job in places:
            first, *more = places[job]
            return httpx.Response(200, json={"jobPostingInfo": {"title": "x", "location": first,
                                                                "additionalLocations": more}})
        return httpx.Response(500)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies(query, location="AZ", client=client, companies=[
                {"name": "Multi Co", "search": {"workday": "https://mco.wd1.myworkdayjobs.com/External"}}])
    found = asyncio.run(go())
    assert found["errors"] == {}
    return {r["title"]: (r["location"], r["notes"]) for r in found["results"]}, calls


def test_a_workday_posting_in_several_places_is_listed_with_them(monkeypatch):
    """Found through the site's own Arizona filter: the places come from each posting, the
    ones in Arizona first. Where they don't show Arizona, or the posting can't be read, it
    stays "N Locations" to check."""
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    listed, calls = workday_multi_site(filters=True)
    assert listed == {
        "Field Service Engineer": ("Phoenix, AZ; Austin, TX; Hillsboro, OR", []),
        "Field Service Engineer II": ("2 Locations", ["location given as '2 Locations'; check the posting"]),
        "Field Service Technician": ("Chandler, AZ", []),
        "Field Service Engineer III": ("3 Locations", ["location given as '3 Locations'; check the posting"]),
        "Field Service Specialist": ("Tempe, AZ", []),
    }
    # only the postings without a single place are read, each once (a failing one up to 3 times)
    read = [c.rsplit("/", 1)[-1] for c in calls if "/External/job/" in c]
    assert sorted(set(read)) == ["FSE_R1", "FSE_R2", "FSE_R4", "FSS_R5"] and read.count("FSE_R1") == 1


def test_a_workday_posting_two_wordings_find_is_read_for_its_places_once(monkeypatch):
    """A "7 Locations" posting turns up under most wordings of a search: its places are read the
    first time and known after (one that couldn't be read is tried again)."""
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    listed, calls = workday_multi_site(filters=True, query="field service | service engineer")
    assert listed["Field Service Engineer"] == ("Phoenix, AZ; Austin, TX; Hillsboro, OR", [])
    read = [c.rsplit("/", 1)[-1] for c in calls if "/External/job/" in c]
    assert read.count("FSE_R1") == 1 and read.count("FSS_R5") == 1
    assert read.count("FSE_R4") == 6  # (three tries a wording: it can't be read)


def test_a_workday_site_without_a_place_filter_drops_multi_site_jobs_elsewhere(monkeypatch):
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    listed, _ = workday_multi_site(filters=False)
    assert listed == {
        "Field Service Engineer": ("Phoenix, AZ; Austin, TX; Hillsboro, OR", []),
        # Austin and Hillsboro only: not in Arizona
        "Field Service Technician": ("Chandler, AZ", []),
        "Field Service Engineer III": ("3 Locations", ["location given as '3 Locations'; check the posting"]),
        "Field Service Specialist": ("Tempe, AZ", []),
    }


# Nikon Precision's UKG Pro board: the page's own search call (50 at a time) and its answer
UKG_PAGE_BODY = {"opportunitySearch": {"Top": 50, "Skip": 0, "QueryString": "", "OrderBy": [
    {"Value": "postedDateDesc", "PropertyName": "PostedDate", "Ascending": False}],
    "Filters": [{"t": "TermsSearchFilterDto", "fieldName": 4, "extra": None, "values": []}]},
    "matchCriteria": {"PreferredJobs": [], "Educations": [], "LicenseAndCertifications": [], "Skills": [],
                      "hasNoLicenses": False, "SkippedSkills": []}}


def ukg_place(city, code, description):
    return {"LocalizedDescription": description, "Address": {"City": city, "State": {"Code": code, "Name": "Arizona"}}}


UKG_ANSWER = {"totalCount": 3, "opportunities": [
    {"Id": "a0a2a8f5", "Title": "NRCA Optical Scientist Graduate-Level Intern (Summer 2027)",
     "RequisitionNumber": "NRCAO001457", "Locations": [ukg_place("Oro Valley", "AZ", "Tucson, Arizona")],
     "PostedDate": "2026-09-29T22:59:48.553Z"},
    {"Id": "532a7dc9", "Title": "Field Service Engineer", "RequisitionNumber": "FIELD001451",
     "Locations": [ukg_place("Chandler", "AZ", "Arizona"), ukg_place(None, "AZ", "Phoenix, AZ")],
     "PostedDate": "2026-07-10T18:41:41.306Z"},
    {"Id": "77aa", "Title": "Field Service Engineer", "RequisitionNumber": "FIELD001460",
     "Locations": [{"LocalizedDescription": "Hillsboro, OR",
                    "Address": {"City": "Hillsboro", "State": {"Code": "OR"}}}],
     "PostedDate": "2026-08-01T00:00:00Z"}]}


def test_ukg_board_is_read_in_the_browser(srv, monkeypatch):
    """Nikon Precision's UKG Pro board loads its openings from its own API; the page makes
    the call, asked for the whole board, and titles are matched here."""
    calls = captured(srv, monkeypatch, UKG_ANSWER, body=UKG_PAGE_BODY)
    out = asyncio.run(srv.search_company_jobs("field service | customer engineer", companies=["Nikon"], location="AZ"))
    board = "https://recruiting2.ultipro.com/NIK1001NIKON/JobBoard/f11a0b52-5153-4c12-ad2c-b7f3b0a74112/"
    assert [(r["title"], r["location"], r["url"], r["external_id"], r["posted"], r["ats"]) for r in out["results"]] == [
        ("Field Service Engineer", "Chandler, AZ; Phoenix, AZ", f"{board}OpportunityDetail?opportunityId=532a7dc9",
         "FIELD001451", "2026-07-10", "ukg")]  # the intern and the Oregon opening are left out
    assert [(c.url, c.url_part, c.sent["opportunitySearch"]["Skip"], c.sent["opportunitySearch"]["Top"])
            for c in calls] == [(f"{board}?q=&o=postedDateDesc", "/JobBoardView/LoadSearchResults", 0, 200)]
    # the rest of the page's call kept
    assert all(c.sent["matchCriteria"] == UKG_PAGE_BODY["matchCriteria"] for c in calls)
    assert not out["errors"] and out["results"][0]["company"] == "Nikon Precision"


def test_ukg_rewrite_leaves_other_calls_alone():
    from job_apply.search import ukg_board_url, ukg_rewrite
    assert ukg_rewrite({"filters": []}) is None and ukg_rewrite(None) is None
    assert ukg_board_url("https://recruiting2.ultipro.com/T/JobBoard/B?q=&o=postedDateDesc") == \
        "https://recruiting2.ultipro.com/T/JobBoard/B/"


# Edwards on SuccessFactors' newer search: the page's own search call and its answer
RMK_PAGE_BODY = {"locale": "en_US", "pageNumber": 0, "sortBy": "", "keywords": "", "location": "",
                 "facetFilters": {"filter1": ["Edwards"], "mfield3": ["United States"]}, "brand": "", "skills": [],
                 "categoryId": 0, "alertId": "", "rcmCandidateId": ""}
RMK_FACETS_BODY = {"facetingOnly": True, "categoryId": 0, "locale": "en_US", "keywords": "", "location": "",
                   "facetFields": ["filter1", "mfield3"], "facetFilters": {"filter1": ["Edwards"]}}


def rmk_job(job_id, title, slug, start="7/27/26"):
    return {"response": {"supportedLocales": ["en_US"], "filter1": ["Edwards"], "unifiedUrlTitle": slug,
                         "unifiedStandardStart": start, "filter2": ["Service"], "id": job_id,
                         "unifiedStandardTitle": title, "urlTitle": slug}}


RMK_ANSWER = {"totalJobs": 4, "jobSearchResult": [
    rmk_job("160986", "Workshop Technician - CA", "Workshop-Technician-CA", "5/27/26"),
    rmk_job("172120", "Onsite Service Engineer - AZ", "Onsite-Service-Engineer-AZ"),
    rmk_job("172852", "Assembly &amp; Test Technician (Edwards Vacuum)",
            "Assembly-&amp;-Test-Technician-%28Edwards-Vacuum%29", "8/7/26"),
    {"response": {"unifiedStandardTitle": "no id"}}]}


def edwards_posting(title, *lines):
    """An Edwards posting's header as SuccessFactors draws it: unlabelled lines under the title."""
    token = ('<div class="joblayouttoken displayDTM marginTopNone"><div class="inner"><div class="row">'
             '<div class="col-xs-12 fontalign-left"><span class="rtltextaligneligible"{attr} lang="en-US">{text} '
             '</span></div></div></div></div>')
    return ('<html><body><div class="jobDisplay">' + token.format(attr=' itemprop="title"', text=title)
            + "".join(token.format(attr="", text=line) for line in lines)
            + "<p>Job Description</p></div></body></html>")


def test_successfactors_search_is_read_in_the_browser(srv, monkeypatch):
    """Edwards' search answers only its page; the page's own call gets each wording. The state
    Edwards puts at the end of some titles is their location; the others' postings say it."""
    reads = []

    async def fake_read(url, client=None):
        reads.append(url)
        return edwards_posting("Assembly &amp; Test Technician (Edwards Vacuum)", "Manufacturing", "", "Chandler AZ",
                               "United States", "On-Site")

    monkeypatch.setattr(search_module, "read_page", fake_read)
    edwards = ("https://www.jobs.atlascopcogroup.com/search/?q=&facetFilters=%7B%22filter1%22%3A%5B%22Edwards%22%5D"
               "%2C%22mfield3%22%3A%5B%22United+States%22%5D%7D")
    calls = captured(srv, monkeypatch, RMK_ANSWER, body=RMK_PAGE_BODY)
    out = asyncio.run(srv.search_company_jobs("field service", companies=["Edwards"], location="AZ"))
    got = {r["title"]: r for r in out["results"]}
    assert set(got) == {"Onsite Service Engineer - AZ", "Assembly & Test Technician (Edwards Vacuum)"}  # CA left out
    onsite = got["Onsite Service Engineer - AZ"]
    assert (onsite["location"], onsite["posted"], onsite["url"]) == (
        "AZ", "2026-07-27", "https://www.jobs.atlascopcogroup.com/job/Onsite-Service-Engineer-AZ/172120-en_US")
    assembly = got["Assembly & Test Technician (Edwards Vacuum)"]
    assert (assembly["location"], assembly["notes"]) == ("Chandler, AZ", [])  # read off its posting
    # the CA and AZ titles say where they are; only the third posting is read
    assert [url.rsplit("/", 1)[-1] for url in reads] == ["172852-en_US"]
    assert [(c.url, c.url_part, c.sent["keywords"], c.sent["pageNumber"]) for c in calls] == [
        (edwards, "/services/recruiting/v1/jobs", "field service", 0)]  # 4 openings: one page
    assert all(not c.want(RMK_FACETS_BODY) and c.want(RMK_PAGE_BODY) for c in calls)  # the facet-only call is skipped
    assert all(c.sent["facetFilters"] == RMK_PAGE_BODY["facetFilters"] for c in calls)  # still Edwards, still the US
    assert not out["errors"]


def test_successfactors_search_pages_through_results():
    from job_apply.search import Listing, rmk_search

    pages = []

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        page = rewrite(json.loads(json.dumps(RMK_PAGE_BODY)))["pageNumber"]
        pages.append(page)
        return {"totalJobs": 23, "jobSearchResult": [rmk_job(f"{page}{i}", f"Service Engineer {page}{i} - AZ", "x")
                                                      for i in range(10 if page < 2 else 3)]}

    async def read(url):
        raise AssertionError(f"read {url}, though its title says where it is")

    found: list[Listing] = []
    asyncio.run(rmk_search(capture, {"url": "https://jobs.example.com/search/?q="}, "service", found, read=read))
    assert pages == [0, 1, 2] and len(found) == 23
    assert found[0].url == "https://jobs.example.com/job/x/00-en_US" and found[0].location == "AZ"


def test_successfactors_search_without_a_full_address_is_searched_at_https():
    """A person's own employer list with the search page's address missing its https:// is
    searched at https://, as the classic SuccessFactors search already does, not failed with
    "'NoneType' object has no attribute 'group'"."""
    from job_apply.search import Listing, rmk_search

    opened = []

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        opened.append(url)
        return {"totalJobs": 1, "jobSearchResult": [{"response": {
            "id": "171942", "unifiedStandardTitle": "Field Service Engineer - AZ", "unifiedUrlTitle": "FSE"}}]}

    async def read(url):
        raise AssertionError("the title names the state")

    found: list[Listing] = []
    asyncio.run(rmk_search(capture, {"url": "jobs.example.com/search/?q="}, "service", found, read))
    assert opened == ["https://jobs.example.com/search/?q="]
    assert [x.url for x in found] == ["https://jobs.example.com/job/FSE/171942-en_US"]


def test_edwards_postings_without_a_state_are_read_for_their_place():
    """Most Edwards titles carry no state (live, Oct 2026: Field Service Engineer in Phoenix
    and in San Jose); each posting's header names its city and state."""
    from job_apply.search import Listing, rmk_search

    reads = []
    places = {"171942": ("Service", "", "Phoenix AZ", "United States", "On-Site"),
              "170917": ("Service", "", "San Jose CA", "United States", "On-Site"),
              "155395": ("Service", "", "United States", "On-Site")}  # no city: stays unknown

    async def read(url):
        reads.append(url)
        job_id = url.rsplit("/", 1)[-1].split("-")[0]
        if job_id == "160001":
            raise httpx.ConnectError("unreachable")
        return edwards_posting("Field Service Engineer", *places[job_id])

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        rewrite(json.loads(json.dumps(RMK_PAGE_BODY)))
        return {"totalJobs": 5, "jobSearchResult": [
            rmk_job("171942", "Field Service Engineer", "Field-Service-Engineer"),
            rmk_job("170917", "Field Service Engineer", "Field-Service-Engineer"),
            rmk_job("155395", "Field Service Engineer - US EG", "Field-Service-Engineer-US-EG"),
            rmk_job("160001", "Service Engineer", "Service-Engineer"),
            rmk_job("172120", "Onsite Service Engineer - AZ", "Onsite-Service-Engineer-AZ")]}

    found: list[Listing] = []
    site = {"url": "https://jobs.example.com/search/?q="}
    asyncio.run(rmk_search(capture, site, "field service", found, read=read))
    assert {x.external_id: x.location for x in found} == {
        "171942": "Phoenix, AZ", "170917": "San Jose, CA", "155395": "", "160001": "", "172120": "AZ"}
    assert len(reads) == 4  # not the one whose title ends with its state
    asyncio.run(rmk_search(capture, site, "service engineer", found, read=read))  # the next wording
    assert len(reads) == 6  # only the two still unknown are tried again


def test_the_search_tool_reads_a_successfactors_posting_once_whatever_the_wording(srv, monkeypatch):
    """The review of 0.4.53: the search tool runs this search in the browser itself, after search_companies has
    ended, so what was read for one wording must be remembered there (places_read_once), not only inside a
    search_companies run. Two wordings find the same three postings; none shows a place, one can't be read."""
    jobs = [(1, "Field Service Engineer"), (2, "Customer Service Engineer"), (3, "Service Engineer II")]
    reads = []

    async def fake_capture(url, url_part, timeout=25000, want=None, rewrite=None, rewrite_url=None):
        rewrite(json.loads(json.dumps(RMK_PAGE_BODY)))
        return {"totalJobs": len(jobs), "jobSearchResult": [rmk_job(i, t, t.replace(" ", "-")) for i, t in jobs]}

    async def read_page(url, client=None):
        reads.append(url)
        if "/3-" in url:
            raise httpx.ConnectError("unreachable")
        return edwards_posting("Field Service Engineer", "Service", "United States", "On-Site")  # no city

    monkeypatch.setattr(srv.browser, "capture_json", fake_capture)
    monkeypatch.setattr(search_module, "read_page", read_page)
    monkeypatch.setattr(srv, "load_companies", lambda: [
        {"name": "Example Vacuum", "search": {"rmk": {"url": "https://jobs.example.com/search/?q="}}}])
    out = asyncio.run(srv.search_company_jobs("field service | service engineer", companies=["Example Vacuum"]))
    assert len(out["results"]) == 3 and "needs_browser" not in out
    assert sorted(reads) == sorted(set(reads)) and len(reads) == 3, reads
    assert search_module._PLACES_READ.get() is None  # (forgotten once the employer's search ends)


def _rmk_wordings(jobs, reads, read_of, *, tracked):
    """Two wordings of one search finding `jobs` (id, title) again: (the listings, the reads made)."""
    import job_apply.search as search_mod
    from job_apply.search import Listing, rmk_search

    async def read(url):
        reads.append(url)
        return await read_of(url.rsplit("/", 1)[-1].split("-")[0])

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        rewrite(json.loads(json.dumps(RMK_PAGE_BODY)))
        return {"totalJobs": len(jobs), "jobSearchResult": [rmk_job(i, t, t.replace(" ", "-")) for i, t in jobs]}

    found: list[Listing] = []
    site = {"url": "https://jobs.example.com/search/?q="}
    token = search_mod._PLACES_READ.set({} if tracked else None)  # (as a run of the search sets it, or a direct call)
    try:
        asyncio.run(rmk_search(capture, site, "field service", found, read=read))
        asyncio.run(rmk_search(capture, site, "service engineer", found, read=read))
    finally:
        search_mod._PLACES_READ.reset(token)
    return found


def test_a_successfactors_posting_is_requested_once_a_search_whatever_the_wording():
    """A posting that showed no place, or couldn't be read, isn't read again for the next wording that
    finds it (live, Oct 2026: 83 requests for one employer, the same postings 3 or 4 times)."""
    reads = []

    async def read_of(job_id):
        if job_id == "3":
            raise httpx.ConnectError("unreachable")
        return edwards_posting("Field Service Engineer", "Service", "United States", "On-Site")  # no city

    jobs = [("1", "Field Service Engineer"), ("2", "Service Engineer"), ("3", "Field Engineer")]
    found = _rmk_wordings(jobs, reads, read_of, tracked=True)
    assert len(found) == 6 and len(reads) == 3 and len(set(reads)) == 3
    assert {x.location for x in found} == {""}


def test_a_successfactors_posting_read_for_one_wording_gives_its_place_and_workplace_to_the_next():
    reads = []

    async def read_of(job_id):
        return edwards_posting("Field Service Engineer", "Service", "", "Phoenix AZ", "United States", "On-Site")

    for tracked in (True, False):
        reads.clear()
        found = _rmk_wordings([("171942", "Field Service Engineer")], reads, read_of, tracked=tracked)
        assert len(reads) == 1  # (known from what the first wording found, set or not)
        assert [(x.location, x.workplace, x.workplace_source) for x in found] == [
            ("Phoenix, AZ", "onsite", "structured")] * 2


def test_a_successfactors_posting_the_first_wording_did_not_find_is_read_for_the_second():
    import job_apply.search as search_mod
    from job_apply.search import Listing, rmk_search

    reads = []

    async def read(url):
        reads.append(url)
        return edwards_posting("Field Service Engineer", "Service", "", "Phoenix AZ", "United States", "On-Site")

    answers = iter([[("1", "Field Service Engineer")], [("1", "Field Service Engineer"), ("2", "Service Engineer")]])

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        rewrite(json.loads(json.dumps(RMK_PAGE_BODY)))
        jobs = next(answers)
        return {"totalJobs": len(jobs), "jobSearchResult": [rmk_job(i, t, t.replace(" ", "-")) for i, t in jobs]}

    found: list[Listing] = []
    site = {"url": "https://jobs.example.com/search/?q="}
    token = search_mod._PLACES_READ.set({})
    try:
        asyncio.run(rmk_search(capture, site, "field service", found, read=read))
        asyncio.run(rmk_search(capture, site, "service engineer", found, read=read))
    finally:
        search_mod._PLACES_READ.reset(token)
    assert [u.rsplit("/", 1)[-1] for u in reads] == ["1-en_US", "2-en_US"]
    assert [x.location for x in found] == ["Phoenix, AZ"] * 3


def test_a_successfactors_posting_past_the_read_cap_is_read_by_a_later_wording(monkeypatch):
    import job_apply.search as search_mod

    monkeypatch.setattr(search_mod, "RMK_PLACE_PAGES", 1)
    reads = []

    async def read_of(job_id):
        return edwards_posting("Field Service Engineer", "Service", "", "Phoenix AZ", "United States")

    jobs = [("1", "Field Service Engineer"), ("2", "Service Engineer")]
    found = _rmk_wordings(jobs, reads, read_of, tracked=True)
    assert sorted(u.rsplit("/", 1)[-1] for u in reads) == ["1-en_US", "2-en_US"]  # the cap held each wording to one
    assert [x.location for x in found if x.external_id == "2"] == ["", "Phoenix, AZ"]


# Qorvo's search pages (SuccessFactors), as the live site drew them in Oct 2026
SF_ROW = """<tr class="data-row"> <td class="colTitle" headers="hdrTitle"> <span class="jobTitle hidden-phone">
 <a class="jobTitle-link" href="{href}">{title}</a> </span> <div class="jobdetail-phone visible-phone">
 <span class="jobTitle visible-phone"> <a class="jobTitle-link" href="{href}">{title}</a> </span>
 <span class="jobLocation visible-phone"> <span class="jobLocation"> {where} </span></span> </div> </td>
 <td class="colLocation hidden-phone" headers="hdrLocation"> <span class="jobLocation"> {where} </span> </td> </tr>"""
SF_MORE = '<small class="nobr">+{} more…</small>'


def sf_row(job_id, title, where, more=0):
    slug = re.sub(r"\W+", "-", f"{where.split(',')[0]}-{title}")
    return SF_ROW.format(href=f"/job/{slug}/{job_id}/", title=title,
                         where=where + (" " + SF_MORE.format(more) if more else ""))


def sf_page(rows, first, total):
    last = first + len(rows) - 1
    return (f'<html><body><span aria-label="Results {first} – {last}" class="paginationLabel">Results <b>{first} – '
            f'{last}</b> of <b>{total}</b></span><table id="searchresults"><tbody>{"".join(rows)}</tbody></table>'
            "</body></html>")


QORVO_AZ = [sf_row("1421977600", "Analog Design Intern", "Chandler, AZ, US, 85226"),
            sf_row("1420082600", "Test Engineering Intern", "Chandler, AZ, US, 85226"),
            sf_row("1424233200", "Sr Principal Design Engineer", "Greensboro, NC, US, 27409", more=3),
            sf_row("1434607400", "Sr. RFIC Design Engineer", "Greensboro, NC, US, 27409", more=8)]


def run_sf(handler, **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_companies(client=client, companies=[
                {"name": "Qorvo", "search": {"successfactors": "https://careers.qorvo.com"}}], **kw)
    return asyncio.run(go())


def test_successfactors_search_pages_use_the_sites_own_state_search():
    """Given a state, Qorvo's own location search narrows the openings; an opening whose
    first place is elsewhere is only listed because one of its other places is there."""
    asked = []

    def handler(request):
        assert str(request.url).startswith("https://careers.qorvo.com/search/?")
        asked.append(dict(request.url.params))
        return httpx.Response(200, text=sf_page(QORVO_AZ, 1, 4))

    out = run_sf(handler, query="engineer", location="AZ")
    assert asked == [{"q": "engineer", "startrow": "0", "locationsearch": "Arizona"}]
    got = {r["title"]: r for r in out["results"]}
    assert (got["Analog Design Intern"]["url"]
            == "https://careers.qorvo.com/job/Chandler-Analog-Design-Intern/1421977600/")
    assert got["Analog Design Intern"]["location"] == "Chandler, AZ, US, 85226"
    assert got["Sr Principal Design Engineer"]["location"] == "Greensboro, NC, US, 27409 (+3 more); Arizona"
    assert all(not r["notes"] for r in out["results"]) and len(got) == 4
    assert got["Analog Design Intern"]["external_id"] == "1421977600" and not out["errors"]


def test_successfactors_search_pages_through_results_and_keeps_unclear_places():
    """25 openings a page until the count the page gives. Without a state to search, an
    opening shown elsewhere "+3 more" may still be in the user's city: it's kept, flagged."""
    starts = []

    def handler(request):
        start = int(request.url.params["startrow"])
        starts.append(start)
        assert "locationsearch" not in request.url.params
        if start == 0:
            rows = [sf_row("1", "Test Engineer", "Chandler, AZ, US, 85226"),
                    sf_row("2", "Design Engineer", "Greensboro, NC, US, 27409", more=3)]
            rows += [sf_row(str(100 + i), "Process Engineer", "Richardson, TX, US, 75080") for i in range(23)]
        else:
            rows = [sf_row(str(200 + start + i), "Process Engineer", "Richardson, TX, US, 75080")
                    for i in range(25 if start == 25 else 3)]
        return httpx.Response(200, text=sf_page(rows, start + 1, 53))

    out = run_sf(handler, query="engineer", location="Chandler|Phoenix", limit=60)
    assert starts == [0, 25, 50]
    assert [(r["title"], r["notes"]) for r in out["results"]] == [
        ("Design Engineer", ["location given as 'Greensboro, NC, US, 27409 (+3 more)'; check the posting"]),
        ("Test Engineer", [])]




# Amkor's career site (SuccessFactors' older pages), as its script drew the list in Oct 2026
SFC_ROW = ('<tr class="jobResultItem"><td><div role="heading" aria-level="3"><a class="jobTitle" '
           'href="/career?career%5fns=job%5flisting&amp;company=amkor&amp;navBarLevel=JOB%5fSEARCH&amp;'
           'rcm%5fsite%5flocale=en%5fUS&amp;career_job_req_id={req}&amp;selected_lang=en_US&amp;'
           '_s.crb=6LEX%2ba4zKBJnftf%3d">{title}</a></div><div class="noteSection" role="note"><div>Requisition ID: '
           '<span class="jobContentEM">{req}</span> - <span class="jobContentEM">Posted on {posted}</span> - '
           '<span class="jobContentEM">Engineering</span>&nbsp;&nbsp;-&nbsp;&nbsp;<span class="jobContentEM">Regular '
           'Non-Exempt Full-Time Employee</span></div></div></td></tr>')


def sfc_page(rows):
    return (f'<html><body><span class="jobCount">{len(rows)} Jobs</span><table>'
            f'<tbody>{"".join(rows)}</tbody></table></body></html>')


def test_amkor_list_is_read_in_the_browser_and_its_postings_say_where(srv, monkeypatch):
    """Amkor's list is drawn by its page's script, 50 to a page, and its rows name no place: titles
    are matched here, and each match's posting says where the job is."""
    rows = [SFC_ROW.format(req="29111", title="Equipment Technician (ATA)", posted="10/01/2026"),
            SFC_ROW.format(req="29112", title="Field Service Engineer", posted="09/30/2026"),
            SFC_ROW.format(req="29113", title="Logistics Analyst", posted="09/29/2026"),
            SFC_ROW.format(req="29114", title="Equipment Technician", posted="09/28/2026"),
            SFC_ROW.format(req="29115", title="Field Service Engineer II", posted="09/27/2026")]
    places = {"29111": "This position is based at our Peoria, Arizona factory.", "29112": "Based in Austin, TX.",
              "29114": "Join us at our headquarters in Tempe, AZ."}
    asked, reads = [], []

    async def fake_pages(url, row_selector, per_page=None, next_button=None, max_pages=5):
        asked.append((url, row_selector, per_page, next_button))
        return [sfc_page(rows[:3]), sfc_page(rows[3:])]

    async def fake_read(url, client=None):
        reads.append(url)
        req = re.search(r"career_job_req_id=(\d+)", url).group(1)
        if req not in places:
            raise httpx.ConnectError("unreachable")
        return f"<html><body><div>Job Description</div><p>{places[req]}</p></body></html>"

    monkeypatch.setattr(srv.browser, "listing_pages", fake_pages)
    monkeypatch.setattr(search_module, "read_page", fake_read)
    out = asyncio.run(srv.search_company_jobs("field service | equipment technician", companies=["Amkor"],
                                              location="AZ"))
    got = {r["title"]: (r["location"], r["posted"], r["notes"]) for r in out["results"]}
    assert got == {  # Austin is left out, the analyst wasn't asked for, an unreadable posting is flagged
        "Equipment Technician (ATA)": ("Peoria, AZ", "2026-10-01", []),
        "Equipment Technician": ("Tempe, AZ", "2026-09-28", []),
        "Field Service Engineer II": ("", "2026-09-27", ["no location given; check the posting"])}
    assert len(reads) == 4  # the matches only
    page = ("https://career8.successfactors.com/career?company=amkor&career_ns=job_listing_summary"
            "&navBarLevel=JOB_SEARCH")
    assert asked == [(page, "tr.jobResultItem", ("li.per_page select", "50"), "li.paginationArrowContainer.next > a")]
    tech = next(r for r in out["results"] if r["title"] == "Equipment Technician (ATA)")
    assert tech["url"] == ("https://career8.successfactors.com/career?career_ns=job_listing&company=amkor"
                           "&navBarLevel=JOB_SEARCH&rcm_site_locale=en_US&career_job_req_id=29111&selected_lang=en_US")
    assert not out["errors"]



# Benchmark's Infor CloudSuite board: the page's list call and a posting card, as seen in Oct 2026
INFOR_CALL = ("https://css-benchmark-prd.inforcloudsuite.com/hcm/Jobs/list/JobPosting.JobSearchCardViewList?pageop=load"
              "&pagesize=10&dependentList=true&relation=JobBoard%281%2CEXTERNAL%29.Postings&csk.JobBoard=EXTERNAL")


def infor_card(job_id, title, where, begin, link=True):
    href = (f"https://CSS-BENCHMARK-PRD.INFORCLOUDSUITE.COM:443/hcm/Jobs/navigation/JobPosting%5BJobPostingSet%5D"
            f"%281%2C{job_id}%2C1%29.JobPostingDisplayNav?csk.HROrganization&#61;1&amp;csk.JobBoard&#61;EXTERNAL"
            "&amp;web10x&#61;true")
    fields = {"Description": {"value": title, "size": 100}, "LocationOfJob": {"value": where},
              "PostingDateRange_prd_Begin": {"value": begin}, "JobId": {"value": job_id},
              "CategoryDescriptionForSort": {"value": "Manufacturing / Production"}}
    if link:
        fields["_op_JobPostingCardViewLabelLinkBack_spc_translation_cp_"] = {
            "value": f'<a href="{href}">{title} - {job_id}</a>'}
    return {"resourceId": f"JobPosting[JobPostingSet](1,{job_id},1)", "fields": fields}


def test_benchmark_board_is_read_in_the_browser(srv, monkeypatch):
    """Benchmark's Infor board answers its own page, 10 postings at a time: that call is asked
    for 200, and titles and places are matched here."""
    cfg_url = next(c for c in search_module.load_companies()
                   if c["name"] == "Benchmark Electronics")["search"]["infor"]["url"]
    calls = captured(srv, monkeypatch, {"dataViewSet": {"pagingInfo": {"pageSize": 200, "hasNext": False}, "data": [
        infor_card("12460", "Manufacturing Technician I", "Arizona:Mesa", "20260930"),
        infor_card("12529", "Precision Inspector II", "Arizona:Tempe", "20261006"),
        infor_card("12554", "Production Inspector I", "Minnesota:Rochester", "20261006"),
        infor_card("12555", "Test Technician", "Arizona:Tempe", "20261001", link=False),  # no way to it
        infor_card("12497", "PCB Assembler II", "ROU:BV:Ghimbav", "20261006")]}})
    out = asyncio.run(srv.search_company_jobs("technician | inspector", companies=["Benchmark"], location="AZ"))
    got = {r["title"]: (r["location"], r["posted"], r["url"]) for r in out["results"]}
    assert got == {  # Rochester left out; the assembler wasn't asked for
        "Manufacturing Technician I": ("Mesa, AZ", "2026-09-30", (
            "https://css-benchmark-prd.inforcloudsuite.com/hcm/Jobs/navigation/"
            "JobPosting%5BJobPostingSet%5D%281%2C12460%2C1%29.JobPostingDisplayNav?csk.HROrganization=1"
            "&csk.JobBoard=EXTERNAL&web10x=true")),
        "Precision Inspector II": ("Tempe, AZ", "2026-10-06", (
            "https://css-benchmark-prd.inforcloudsuite.com/hcm/Jobs/navigation/"
            "JobPosting%5BJobPostingSet%5D%281%2C12529%2C1%29.JobPostingDisplayNav?csk.HROrganization=1"
            "&csk.JobBoard=EXTERNAL&web10x=true"))}
    assert [(c.url, c.url_part, c.rewrite_url(INFOR_CALL)) for c in calls] == [
        (cfg_url, "JobPosting.JobSearchCardViewList", INFOR_CALL.replace("pagesize=10", "pagesize=200"))]
    assert not out["errors"]


def test_infor_places():
    from job_apply.search import _infor_place

    assert _infor_place("Arizona:Tempe") == "Tempe, AZ"
    assert _infor_place("MX:BC:Tijuana") == "Tijuana, BC, MX"
    assert _infor_place("Jalisco: El Salto") == "El Salto, Jalisco"
    assert _infor_place("Remote") == "Remote"


def test_oracle_search_pages_past_the_first_25():
    """Oracle answers 25 at a time: onsemi's "technician" search has 200+, and Arizona's
    can be on any page."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        asked.append(url)
        m = re.search(r"offset=(\d+),", url)
        start = int(m.group(1)) if m else 0
        reqs = [{"Id": str(1000 + n), "Title": f"Equipment Technician {n}",
                 "PrimaryLocation": "Phoenix, AZ, United States" if n in (30, 140) else "Austin, TX, United States"}
                for n in range(start, min(start + 25, 150))]
        return httpx.Response(200, json={"items": [{"TotalJobsCount": 150, "requisitionList": reqs}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("equipment technician", location="AZ", client=client, companies=[
                {"name": "Oracle Co", "search": {"oracle": {"host": "abcd.fa.us2.oraclecloud.com", "site": "CX_1"}}}])
    found = asyncio.run(go())
    assert found["errors"] == {}
    assert [r["title"] for r in found["results"]] == ["Equipment Technician 140", "Equipment Technician 30"]
    # (asked for 200 at once, it gives 25: each page is read, and none past the last)
    assert len(asked) == 6 and "offset=" not in asked[0] and "limit=200,offset=25," in asked[1]


def test_broad_us_listings_are_flagged_not_dropped():
    """Field-service and travel jobs are often posted with only the country and a word or two:
    the person could take them from Arizona, so they're kept and marked "check the posting"."""
    az = location_terms("AZ")
    for broad in ("US - Multiple Locations", "Multiple Locations, US", "Field Based - US", "Remote - US (Field Based)",
                  "Remote - United States (Travel)", "Home Based - USA", "Anywhere in the US", "US Nationwide",
                  "North America", "Work From Home, US"):
        assert location_matches(broad, az) is None, broad
    # another state alone, its code also an English word (Edwards lists Oregon jobs as "OR", live)
    for elsewhere in ("Remote - Canada", "Remote, Japan", "US - Texas", "Remote - TX", "OR", "Onsite - OR"):
        assert location_matches(elsewhere, az) is False, elsewhere


def test_an_area_city_listed_beside_another_state_is_in_the_area():
    az = location_terms("AZ")
    for here in ("Austin, TX; Chandler", "Chandler (Office); Austin, TX", "Hillsboro, OR or Chandler", "Phoenix / LA",
                 "Chandler - WORK IN OFFICE"):
        assert location_matches(here, az) is True, here
    for elsewhere in ("Indianapolis, IN", "Portland OR 97201", "US-IN-Indianapolis", "Peoria, IL; Austin, TX"):
        assert location_matches(elsewhere, az) is False, elsewhere


def test_a_location_as_a_person_types_it():
    for typed in ("Phoenix AZ", "Phoenix Arizona", "Phoenix, AZ 85001", "Arizona (Phoenix area)"):
        terms = location_terms(typed)
        assert {"phoenix", "az", "arizona", "chandler"} <= set(terms), (typed, terms)
        assert location_matches("Tempe, Arizona", terms) and location_matches("Phoenix, OR", terms) is False
    for metro in ("Greater Phoenix", "Phoenix metro", "Phoenix area"):
        assert location_matches("Phoenix, AZ", location_terms(metro)) is True, metro
    # cities alone: the state they're in, not another state's city of the same name
    cities = location_terms("Phoenix|Chandler")
    assert location_matches("Chandler, AZ", cities) is True
    assert location_matches("Phoenix, OR", cities) is False and location_matches("Chandler, TX", cities) is False


def test_a_workday_remote_us_job_is_kept_when_the_site_lists_no_area_place():
    """The site's place filter has no Arizona value: its "3 Locations" jobs aren't in the area,
    but a "Remote - United States" one could be done from it. A posting whose place is null
    doesn't fail the company's search."""
    facets = [{"facetParameter": "locations", "values": [
        {"id": "tx", "descriptor": "Austin, TX", "count": 2},
        {"id": "us", "descriptor": "Remote - United States", "count": 1}]}]
    postings = [
        {"title": "Field Service Engineer", "externalPath": "/job/x/FSE_R1", "locationsText": "Remote - United States",
         "postedOn": "Posted Today", "bulletFields": ["R1"]},
        {"title": "Field Service Engineer II", "externalPath": "/job/x/FSE_R2", "locationsText": "3 Locations",
         "postedOn": "Posted Today", "bulletFields": ["R2"]},
        {"title": "Field Service Technician", "externalPath": "/job/x/FST_R3", "locationsText": None,
         "postedOn": None, "bulletFields": ["R3"]},
    ]

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # a posting's own page: nowhere to say
            return httpx.Response(200, json={"jobPostingInfo": {}})
        return httpx.Response(200, json={"total": 3, "facets": facets, "jobPostings": postings})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_module._workday(client, "https://adco.wd1.myworkdayjobs.com/External", "field service",
                                                20, location_terms("AZ"))
    found = asyncio.run(go())
    assert [x.title for x in found] == ["Field Service Engineer", "Field Service Technician"]


def _paged(total: int, area_at: set[int]):
    def place(n: int) -> str:
        return "Chandler, AZ" if n in area_at else "Boise, ID"
    return place


def test_eightfold_and_smartrecruiters_read_on_for_the_area():
    """Neither search takes the area (Micron's "Arizona" finds nothing), so with the area
    filtered here they read past the first 60: Arizona's openings can be far down."""
    place = _paged(150, {120, 130})
    asked = {"eightfold": [], "smartrecruiters": []}

    def answer(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        if "eightfold" in request.url.host or "efco" in request.url.host:
            start = int(q.get("start") or 0)
            asked["eightfold"].append(start)
            positions = [{"id": n, "name": f"Field Service Engineer {n}", "locations": [place(n)],
                          "canonicalPositionUrl": f"https://careers.efco.com/careers/job/{n}"}
                         for n in range(start, min(start + 10, 150))]
            return httpx.Response(200, json={"data": {"positions": positions, "count": 150}})
        offset = int(q.get("offset") or 0)
        asked["smartrecruiters"].append(offset)
        content = [{"id": str(n), "name": f"Field Service Engineer {n}",
                    "location": {"city": "Chandler" if n in (120, 130) else "Boise",
                    "region": "AZ" if n in (120, 130) else "ID", "country": "us"},
                    "releasedDate": "2026-10-01T00:00:00Z"}
                   for n in range(offset, min(offset + 100, 150))]
        return httpx.Response(200, json={"content": content, "totalFound": 150})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("field service", location="AZ", client=client, companies=[
                {"name": "Eightfold Co", "search": {"eightfold": {"host": "careers.efco.com", "domain": "efco.com"}}},
                {"name": "SR Co", "search": {"smartrecruiters": "srco"}}])
    found = asyncio.run(go())
    assert found["errors"] == {}
    by = {}
    for r in found["results"]:
        by.setdefault(r["company"], []).append(r["title"])
    assert sorted(by.get("Eightfold Co", [])) == ["Field Service Engineer 120", "Field Service Engineer 130"], found
    assert sorted(by.get("SR Co", [])) == ["Field Service Engineer 120", "Field Service Engineer 130"], found
    assert asked["smartrecruiters"] == [0, 100]


def test_oracle_keeps_two_places_of_one_city_name():
    merged = search_module._merge_places(["Peoria, IL, United States", "Peoria, AZ, US",
                                          "Scottsdale, AZ, United States", "Scottsdale, AZ, US"])
    assert merged == "Peoria, IL, United States; Peoria, AZ, US; Scottsdale, AZ, United States"


def test_companies_are_picked_by_whole_words():
    companies = [{"name": n} for n in ["ASML", "ASM (ASM America)", "Intel", "Tokyo Electron (TEL)", "Lam Research"]]
    pick = search_module._pick
    assert [c["name"] for c in pick(companies, ["TEL"])] == ["Tokyo Electron (TEL)"]
    assert [c["name"] for c in pick(companies, ["ASM"])] == ["ASM (ASM America)"]
    assert [c["name"] for c in pick(companies, ["Lam Research", "intel"])] == ["Intel", "Lam Research"]


def test_a_state_named_whole_or_a_city_named_for_one():
    """"West Virginia" is West Virginia, not Virginia after "West"; "Kansas City, MO" and
    "Arizona City" are places, not a state with "City" after it."""
    wv = location_terms("West Virginia")
    assert location_matches("Charleston, WV", wv) is True and location_matches("Richmond, VA", wv) is False
    assert location_matches("Morgantown, West Virginia", wv) is True
    assert "ks" not in location_terms("Kansas City, MO") and "mo" in location_terms("Kansas City, MO")
    assert location_terms("Arizona City") == ["arizona city"]
    assert "az" in location_terms("Arizona - Phoenix")  # set apart: a state first


def test_a_city_named_alone_beside_its_fuller_self_is_one_place():
    merged = search_module._merge_places(["Phoenix", "Phoenix, AZ, United States", "Casa Grande",
                                          "Casa Grande, AZ, US", "Tucson"])
    assert merged == "Phoenix, AZ, United States; Casa Grande, AZ, US; Tucson"


def test_a_company_is_picked_by_the_start_of_its_name():
    companies = [{"name": n}
                 for n in ["Applied Materials", "ASM (ASM America)", "ASML", "Microchip Technology", "Micron"]]
    pick = search_module._pick
    assert [c["name"] for c in pick(companies, ["Applied Material"])] == ["Applied Materials"]
    assert [c["name"] for c in pick(companies, ["Micro"])] == ["Microchip Technology", "Micron"]
    assert [c["name"] for c in pick(companies, ["ASM"])] == ["ASM (ASM America)"]  # a short code: whole words only


def test_a_persons_own_employer_list_is_searched_instead(job_apply_home):
    """Someone looking for other work (HR in Phoenix) keeps their own list in their own
    folder: it's searched in place of the plugin's, or beside it with include_builtin, their
    entry winning for an employer both name. A broken file says which file."""
    builtin = search_module.load_companies()
    assert any(c["name"] == "Intel" for c in builtin)
    own = job_apply_home / "companies.yaml"
    own.write_text("companies:\n  - name: Example Health\n"
                   "    careers_url: https://example.wd1.myworkdayjobs.com/Careers\n"
                   "    search: {workday: https://example.wd1.myworkdayjobs.com/Careers}\n"
                   "  - name: Intel\n    careers_url: https://jobs.example.com/intel\n", encoding="utf-8")
    assert [c["name"] for c in search_module.load_companies()] == ["Example Health", "Intel"]
    assert search_module.companies_path() == own
    own.write_text(own.read_text(encoding="utf-8") + "include_builtin: true\n", encoding="utf-8")
    both = search_module.load_companies()
    assert len(both) == len(builtin) + 1 and [c["careers_url"] for c in both if c["name"] == "Intel"] == \
        ["https://jobs.example.com/intel"]
    own.write_text("companies:\n  - name: [oops\n", encoding="utf-8")
    with pytest.raises(ValueError, match="companies.yaml can't be read"):
        search_module.load_companies()


def test_a_persons_own_file_can_name_the_plugins_lists(job_apply_home, monkeypatch, tmp_path):
    """`lists: [phoenix-metro, semiconductor-az]` searches both (an employer in two lists
    once), with the person's own entries first; a list the plugin doesn't have says which it has."""
    from job_apply import config

    root = tmp_path / "plugin"
    (root / "data" / "lists").mkdir(parents=True)
    (root / "data" / "companies.yaml").write_text("companies:\n  - {name: Intel, careers_url: https://a.example}\n"
                                                  "  - {name: Microchip, careers_url: https://b.example}\n",
                                                  encoding="utf-8")
    (root / "data" / "lists" / "phoenix-metro.yaml").write_text(
        "companies:\n  - {name: Example Health, careers_url: https://c.example}\n"
        "  - {name: Intel, careers_url: https://d.example}\n", encoding="utf-8")
    monkeypatch.setattr(config, "PLUGIN_ROOT", root)
    assert list(search_module.employer_lists()) == ["semiconductor-az", "phoenix-metro"]
    own = job_apply_home / "companies.yaml"
    own.write_text("lists: [phoenix-metro, semiconductor-az]\ncompanies:\n"
                   "  - {name: Example Bank, careers_url: https://e.example}\n", encoding="utf-8")
    got = search_module.load_companies()
    assert [(c["name"], c["careers_url"]) for c in got] == [
        ("Example Bank", "https://e.example"), ("Example Health", "https://c.example"), ("Intel", "https://d.example"),
        ("Microchip", "https://b.example")]
    own.write_text("lists: [phoenix]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no employer list named 'phoenix'.*phoenix-metro"):
        search_module.load_companies()
    own.write_text("lists: ../../etc/passwd\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no employer list named"):
        search_module.load_companies()


def test_a_persons_own_entries_stay_as_written_and_cover_the_lists_same_sites(job_apply_home, monkeypatch, tmp_path):
    """Two entries of their own under one name (two sites of one employer) are both searched;
    a list's entry for a site one of theirs already searches, under another name ("Mayo
    Clinic (Arizona)"), is left out; `lists:` written as anything but names is said to be wrong."""
    from job_apply import config

    root = tmp_path / "plugin"
    (root / "data" / "lists").mkdir(parents=True)
    (root / "data" / "companies.yaml").write_text("companies: []\n", encoding="utf-8")
    (root / "data" / "lists" / "phoenix-metro.yaml").write_text(
        "companies:\n  - name: Mayo Clinic (Arizona)\n    careers_url: https://a.example\n"
        "    search: {oracle: {site: CX_1, host: fa.example.oraclecloud.com}}\n"
        "  - {name: Example Bank, careers_url: https://b.example}\n", encoding="utf-8")
    monkeypatch.setattr(config, "PLUGIN_ROOT", root)
    own = job_apply_home / "companies.yaml"
    own.write_text("lists: [phoenix-metro]\ncompanies:\n"
                   "  - {name: Robert Half, careers_url: https://c.example,"
                   " search: {workday: 'https://rh.wd1.myworkdayjobs.com/A'}}\n"
                   "  - {name: Robert Half, careers_url: https://d.example,"
                   " search: {workday: 'https://rh.wd1.myworkdayjobs.com/B'}}\n"
                   "  - name: Mayo Clinic\n    careers_url: https://e.example\n"
                   "    search: {oracle: {host: fa.example.oraclecloud.com, site: CX_1}}\n", encoding="utf-8")
    assert [c["careers_url"] for c in search_module.load_companies()] == \
        ["https://c.example", "https://d.example", "https://e.example", "https://b.example"]
    own.write_text("lists:\n  phoenix-metro: true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="should be a list of the plugin's list names"):
        search_module.load_companies()
    own.write_text("- phoenix-metro\n", encoding="utf-8")
    with pytest.raises(ValueError, match="`lists:`"):
        search_module.load_companies()


def test_a_company_is_picked_by_the_name_asked_for_not_one_inside_it():
    companies = [{"name": n} for n in ["Maricopa County", "Maricopa Community Colleges", "Intel"]]
    pick = search_module._pick
    assert [c["name"] for c in pick(companies, ["Maricopa County Community College District"])] == []
    assert [c["name"] for c in pick(companies, ["Intel Corporation"])] == ["Intel"]
    assert [c["name"] for c in pick(companies, ["Maricopa County"])] == ["Maricopa County"]


def _icims_results(rows: list[tuple[str, str]], page: int, last: int) -> str:
    """An iCIMS results page as Aerotek's draws it: the place among each row's details, and
    links to the other pages (pr=0 is the first)."""
    out = []
    for n, (title, place) in enumerate(rows):
        out.append(f'<div class="row"><div class="col-xs-6 header left"></div>'
                   '<div class="col-xs-12 title"><a class="iCIMS_Anchor" href="https://careers-x.icims.com/jobs/'
                   f'{page}{n}/job-{page}-{n}/job?in_iframe=1"><h3>{title}</h3></a></div>'
                   '<div class="col-xs-12 additionalFields"><dl class="iCIMS_JobHeaderGroup">'
                   '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Category</dt>'
                   '<dd class="iCIMS_JobHeaderData"><span>Recruiting</span></dd></div>'
                   '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField"><span class="sr-only field-label">'
                   f'Location : Location</span></dt><dd class="iCIMS_JobHeaderData"><span>{place}</span></dd></div>'
                   '</dl></div></div>')
    links = "".join(f'<a href="https://careers-x.icims.com/jobs/search?pr={p}&amp;in_iframe=1">{p + 1}</a>'
                    for p in range(last + 1))
    return f'<html><body>{"".join(out)}<div class="iCIMS_Paging">{links}</div></body></html>'


def test_an_icims_rows_place_is_read_from_its_details_and_later_pages_are_read():
    """Aerotek's portal: each row's place sits under "Location" in its details (results used to
    come back unplaced, so nothing was left out as elsewhere), and Arizona openings are on
    page 3 of a national search (only page 1 was read)."""
    from job_apply.search import ICIMS_PAGES, icims_search, parse_icims

    rows = parse_icims(_icims_results([("On Premise Recruiter", "US-WI-Stoughton")], 0, 0),
                       "https://careers-x.icims.com")
    assert [(r.title, r.location) for r in rows] == [("On Premise Recruiter", "US-WI-Stoughton")]

    asked = []
    pages = {0: [("Recruiter", "US-WI-Stoughton")], 1: [("Recruiter", "US-TX-Dallas")],
             2: [("Recruiter", "US-AZ-Tempe")], 3: [("Recruiter", "US-AZ-Phoenix")], 4: [("Recruiter", "US-AZ-Mesa")]}

    async def frames_html(url):
        page = int(parse_qs(urlsplit(url).query).get("pr", ["0"])[0])
        asked.append(page)
        return [_icims_results(pages[page], page, 4)]

    found = []
    asyncio.run(icims_search(frames_html, "careers-x", "recruiter", found))
    assert asked == list(range(ICIMS_PAGES)) == [0, 1, 2, 3]  # a few pages, not every one
    assert [r.location for r in found if r.location.startswith("US-AZ")] == ["US-AZ-Tempe", "US-AZ-Phoenix"]
    asked.clear()

    async def one_page(url):
        asked.append(url)
        return [_icims_results(pages[0], 0, 0)]

    asyncio.run(icims_search(one_page, "careers-x", "recruiter", []))
    assert len(asked) == 1  # a search with one page of results is read once


def test_an_icims_rows_location_type_is_not_its_place():
    """Details named "Location Type" or "Remote Location Eligible" ahead of the row's
    "Location" aren't its place: "Onsite" isn't in Arizona, so the opening was dropped."""
    from job_apply.search import parse_icims

    page = _icims_results([("Recruiter", "US-AZ-Phoenix")], 0, 0).replace(
        '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Category</dt>',
        '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Location Type</dt>'
        '<dd class="iCIMS_JobHeaderData"><span>Onsite</span></dd></div>'
        '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Remote Location Eligible</dt>'
        '<dd class="iCIMS_JobHeaderData"><span>No</span></dd></div>'
        '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Category</dt>')
    assert [r.location for r in parse_icims(page, "https://careers-x.icims.com")] == ["US-AZ-Phoenix"]


def test_an_icims_row_with_no_place_takes_the_one_the_page_counts():
    """Fujifilm's portal (Oct 2026) shows no place in its rows, but the page lists each opening
    for its own counting, with its city and state ("var jobImpressions = [...]")."""
    from job_apply.search import parse_icims

    page = _icims_results([("Senior Maintenance Technician", "")], 0, 0).replace(
        "/jobs/00/", "/jobs/37884/").replace("<body>", """<body><script type="text/javascript">
var jobImpressions = [{"positionType":"Example Materials","location":{"zip":"85212","country":"USA","city":"Mesa",
"state":"AZ"},"company":"AZ Mesa Office","idRaw":37884,"position":1,"title":"Senior Maintenance Technician"},
{"location":{"city":"","state":""},"idRaw":5}];
</script>""")
    assert [(r.title, r.location) for r in parse_icims(page, "https://careers-x.icims.com")] == [
        ("Senior Maintenance Technician", "Mesa, AZ")]
    broken = page.replace('"idRaw":37884', '"idRaw":37884,,')  # unreadable: no place, as before
    assert [r.location for r in parse_icims(broken, "https://careers-x.icims.com")] == [""]
    # read as JSON, whatever comes after it or inside its strings
    for shape in (page.replace('"Senior Maintenance Technician"}', '"Tech [Shift 2];B"}'),
                  page.replace("}];", "}]</script><script>var x = [1];")):
        assert [r.location for r in parse_icims(shape, "https://careers-x.icims.com")] == ["Mesa, AZ"]


def test_an_icims_search_in_a_state_keeps_what_its_filter_found_there():
    """A page lists only an opening's first place for its counting; asked for Arizona, the
    portal's own filter found it there, so an opening first placed in San Jose isn't dropped.
    A place the row shows itself stays as it is."""
    from job_apply.search import icims_search

    counting = """<body><script>var jobImpressions = [{"location":{"city":"San Jose","state":"CA"},"idRaw":1},
{"location":{"city":"Mesa","state":"AZ"},"idRaw":2}];</script>"""

    async def frames_html(url):
        assert "searchLocation=" in url
        page = _icims_results([("Field Service Technician", ""), ("Technician", ""), ("Engineer", "US-MI-Novi"),
                               ("Operator", "")], 0, 0)
        return [page.replace("/jobs/00/", "/jobs/1/").replace("/jobs/01/", "/jobs/2/").replace("<body>", counting)]

    found = []
    asyncio.run(icims_search(frames_html, "careers-x", "technician", found, "AZ"))
    assert [r.location for r in found] == ["San Jose, CA; AZ", "Mesa, AZ", "US-MI-Novi", ""]


def test_an_icims_later_page_that_wont_load_keeps_what_was_found():
    """Page 2 of 4 timing out ended the whole wording's search with an error, throwing away
    the openings already read; a first page that won't load is still an error."""
    from job_apply.search import icims_search

    async def frames_html(url):
        page = int(parse_qs(urlsplit(url).query).get("pr", ["0"])[0])
        if page == 2:
            raise TimeoutError("page 3 didn't load")
        return [_icims_results([("Recruiter", f"US-AZ-Page{page}")], page, 3)]

    found = []
    asyncio.run(icims_search(frames_html, "careers-x", "recruiter", found))
    assert [r.location for r in found] == ["US-AZ-Page0", "US-AZ-Page1"]

    async def down(url):
        raise TimeoutError("the portal is down")

    with pytest.raises(TimeoutError):
        asyncio.run(icims_search(down, "careers-x", "recruiter", []))


def test_a_taleo_career_section_is_searched_with_its_own_pages_request():
    """Kforce's internal jobs (a Taleo career section, Oct 2026): the page's own JSON search,
    which answers HTTP 500 without its time zone headers. Each row's columns are the title, its
    places ("Arizona-Phoenix", as a JSON list in a string) and the date posted. Its total can be
    more than it lists, so a short page ends the reading."""
    asked = []

    def row(i, place, when="Oct 7, 2026"):
        return {"jobId": str(9000 + i), "contestNo": str(26000 + i), "linkedColumn": 0, "locationsColumns": [1],
                "column": [f"Recruiter {i}", json.dumps([place]), when]}

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.headers.get("tz") and request.headers.get("tzname")
        assert str(request.url) == "https://myhiring.kco.com/careersection/rest/jobboard/searchjobs?lang=en&portal=101"
        body = json.loads(request.content)
        asked.append((body["fieldData"]["fields"]["KEYWORD"], body["pageNo"]))
        rows = [row(i, "Texas-Dallas") for i in range(25)] if body["pageNo"] == 1 else [
            row(30, "Arizona-Phoenix"), row(31, "Florida-EE Specific City - WFH", "Sep 1, 2026")]
        return httpx.Response(200, json={"requisitionList": rows,
                                         "pagingData": {"currentPageNo": body["pageNo"], "pageSize": 25,
                                                        "totalCount": 90}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("recruiter", location="AZ", client=client, companies=[
                {"name": "K Co", "search": {"taleo": {"host": "myhiring.kco.com", "section": "ex", "portal": "101"}}}])
    out = asyncio.run(go())
    assert asked == [("recruiter", 1), ("recruiter", 2)]
    assert [(r["title"], r["location"], r["posted"], r["url"]) for r in out["results"]] == [
        ("Recruiter 30", "Phoenix, Arizona", "2026-10-07",
         "https://myhiring.kco.com/careersection/ex/jobdetail.ftl?job=26030&lang=en")]
    assert not out["errors"]


VALLEYWISE_PAGE = """<div class="jobs-section__item p-3"><div class="row"><div class="col-12">
<h4><a href="https://jobs.vwco.org/jobs/2231639-team-specialist">Team Specialist</a></h4>
<a class="btn" href="#" onclick="return pmApplyURL('/jobs/2231639-team-specialist/record_apply_start_return_url');">Apply Now</a>
<div class="row"><div class="col-xs-12 col-sm-6 jobcardtext"><i class="fas fa-map-marker" title="Location"></i>
 Mesa, AZ, United States </div><div class="col-xs-12 col-sm-6 jobcardtext"><i class="fas fa-sitemap" title="Department"></i>
 BH Specialty Clinic - Mesa </div></div></div></div></div>
<div class="jobs-section__item p-3"><h4><a href="/jobs/2230959-hr-specialist">HR Specialist</a></h4>
<div class="jobcardtext"><i class="fas fa-map-marker"></i> Phoenix, AZ, United States</div></div>"""  # noqa: E501


def test_a_talemetry_job_site_is_read_page_by_page():
    """Valleywise Health's Symplr (Talemetry) job site: results drawn on the server, 25 a page,
    each with its place beside a map marker."""
    from job_apply.search import parse_talemetry

    rows = parse_talemetry(VALLEYWISE_PAGE, "https://jobs.vwco.org")
    assert [(r.title, r.location, r.url, r.external_id) for r in rows] == [
        ("Team Specialist", "Mesa, AZ, United States", "https://jobs.vwco.org/jobs/2231639-team-specialist", "2231639"),
        ("HR Specialist", "Phoenix, AZ, United States", "https://jobs.vwco.org/jobs/2230959-hr-specialist", "2230959")]
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=VALLEYWISE_PAGE)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("specialist", location="AZ", client=client, companies=[
                {"name": "VW Co", "search": {"talemetry": "https://jobs.vwco.org"}}])
    out = asyncio.run(go())
    assert asked == ["https://jobs.vwco.org/jobs/search?q=specialist&page=1"]  # a short page: no more to read
    assert [r["title"] for r in out["results"]] == ["HR Specialist", "Team Specialist"]


PCH_PAGE = """<div class="blog-item"><div class="row position"><div class="col-12 col-lg-9 blog-content">
<h2><a href="/Positions/Posting/1064100">Talent Acquisition Coordinator</a></h2>
<div class="d-block d-lg-none mb-3">Recruitment | Full-Time | Phoenix<br/></div>
<article><strong>Posting Note:</strong> Join our recruiting team.</article></div></div></div>
<div class="blog-item"><h2><a href="/Positions/Posting/982403">Allergist Immunologist</a></h2>
<div class="d-block">Allergy and Immunology | Full-Time | Glendale</div></div>
<div class="blog-item"><h2><a href="/Positions/Posting/990001">Recruiter</a></h2>
<div class="d-block">Recruitment | Full-Time | Remote</div></div>"""


def test_phoenix_childrens_board_is_read_whole_and_filtered_by_title():
    """Phoenix Children's own job site lists every opening (about 300) on one page, each with
    "department | schedule | place"; its places are Phoenix-area towns."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=PCH_PAGE)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("talent acquisition | recruiter", location="AZ", client=client, companies=[
                {"name": "PCH Co", "search": {"phoenixchildrens": "https://careers.pchco.org"}}])
    out = asyncio.run(go())
    assert asked == ["https://careers.pchco.org/Positions/"]  # the whole board, once
    assert [(r["title"], r["location"], r["url"]) for r in out["results"]] == [
        ("Recruiter", "Remote", "https://careers.pchco.org/Positions/Posting/990001"),  # (a remote one: no town)
        ("Talent Acquisition Coordinator", "Phoenix, AZ", "https://careers.pchco.org/Positions/Posting/1064100")]


def test_a_taleo_rows_odd_columns():
    """Another Taleo site's rows: a place as plain text, not a JSON list; a row without its
    title column named."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"requisitionList": [
            {"contestNo": "1", "linkedColumn": None, "locationsColumns": [1],
             "column": ["Recruiter", "Arizona-Tempe", "Sep 30, 2026"]},
            {"contestNo": "2", "linkedColumn": 0, "locationsColumns": [1, 7],
             "column": ["HR Generalist", '"Texas-Dallas"']}],
            "pagingData": {"pageSize": 25}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_module._taleo(client, {"host": "jobs.tco.com", "portal": "1"}, "", 20, [])
    found = asyncio.run(go())
    assert [(x.title, x.location, x.posted) for x in found] == [
        ("Recruiter", "Tempe, Arizona", "2026-09-30"), ("HR Generalist", "Dallas, Texas", "")]


def test_a_jibe_site_is_searched_in_one_state_and_links_to_its_icims_postings():
    """iCIMS's Jibe job sites (Sprouts', PetSmart's, State Farm's; Oct 2026) answer their own
    page's JSON search, filtered to a state by name. An opening applied for on an iCIMS portal
    links to its posting there (where the desk applies); another (PetSmart's store jobs, on
    Cadient) to its page on the Jibe site."""
    asked = []

    def job(slug, title, where, apply_url, posted="2026-09-02T17:49:00+0000"):
        return {"data": {"slug": slug, "req_id": slug, "title": title, "full_location": where, "posted_date": posted,
                         "apply_url": apply_url}}

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, json={"totalCount": 2, "jobs": [
            job("374999", "Manager, Human Resources", "Phoenix, Arizona",
                "https://storesupport-sprouts.icims.com/jobs/374999/login"),
            job("6016-1213", "Retail Store Manager", "Casa Grande, Arizona",
                "https://cta.cadienttalent.com/index.jsp?POSTING_ID=6016")]})

    async def go(location):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("human resources", location=location, client=client, companies=[
                {"name": "J Co", "search": {"jibe": "jobs.jco.com"}}])
    out = asyncio.run(go("AZ"))
    assert asked == [{"keywords": "human resources", "page": "1", "limit": "100", "location": "Arizona"}]
    assert [(r["title"], r["location"], r["posted"], r["url"], r.get("company_url")) for r in out["results"]] == [
        ("Manager, Human Resources", "Phoenix, Arizona", "2026-09-02",
         "https://storesupport-sprouts.icims.com/jobs/374999/job", "https://jobs.jco.com/jobs/374999?lang=en-us"),
        ("Retail Store Manager", "Casa Grande, Arizona", "2026-09-02",
         "https://jobs.jco.com/jobs/6016-1213?lang=en-us", None)]
    asked.clear()
    asyncio.run(go(None))
    assert "location" not in asked[0]  # anywhere


JOBVITE_PAGE = """<table><tbody>
<div class="jv-job-item" onclick="window.location.href='/kco/job/oWzEAfwt'">
<div class="jv-job-list-name"><a href="/kco/job/oWzEAfwt">Transportation Recruiter</a></div>
<div class="jv-job-list-location">
            Phoenix,
            Arizona
            </div></div>
<div class="jv-job-item"><div class="jv-job-list-name"><a href="/kco/job/o2pNAfwy">Senior Financial Planning Analyst</a></div>
<div class="jv-job-list-location"> Phoenix, Arizona </div></div>
</tbody></table>"""  # noqa: E501


def test_a_jobvite_board_is_read_whole_and_filtered_by_title():
    """Knight-Swift's Jobvite board lists every office opening on one page, each with its place."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=JOBVITE_PAGE)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("recruiter | talent acquisition", location="AZ", client=client, companies=[
                {"name": "K Co", "search": {"jobvite": "kco"}}])
    out = asyncio.run(go())
    assert asked == ["https://jobs.jobvite.com/kco/jobs"]
    assert [(r["title"], r["location"], r["url"]) for r in out["results"]] == [
        ("Transportation Recruiter", "Phoenix, Arizona", "https://jobs.jobvite.com/kco/job/oWzEAfwt")]


def test_amazon_jobs_is_searched_around_a_place():
    """amazon.jobs answers its search page's JSON search around a place (its address, latitude,
    longitude and radius); without them it searches the world (Tokyo's recruiters first). Each
    opening names every place it's offered in: more than half of its Phoenix-area managers'
    openings were in Seattle or Bellevue first, and in Tempe too (live, Oct 2026)."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        def place(town, state):
            return json.dumps({"city": town, "normalizedStateName": state, "normalizedCountryName": "United States"})
        return httpx.Response(200, json={"hits": 3, "jobs": [
            {"title": "HR Business Partner", "job_path": "/en/jobs/10493265/hr-business-partner",
             "normalized_location": "Phoenix, Arizona, USA", "posted_date": "August  5, 2026", "id_icims": "10493265",
             "locations": [place("Phoenix", "Arizona"), place("PHOENIX", "Arizona")]},  # (one place)
            {"title": "HR Manager", "job_path": "/en/jobs/2/hr-manager",
             "normalized_location": "Seattle, Washington, USA", "posted_date": "Sep 24, 2026",
             "locations": [place("Seattle", "Washington"), place("Tempe", "Arizona")]},
            {"title": "Recruiter", "job_path": "/en/jobs/1/recruiter",
             "normalized_location": "Seattle, Washington, USA", "posted_date": "Sep 24, 2026",
             "locations": [place("Seattle", "Washington")]}]})

    async def go(location):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("human resources | hr business partner", location=location, client=client,
                                          companies=[{"name": "A Co", "search": {"amazon": {
                                              "loc_query": "Phoenix, AZ, USA", "latitude": 33.44825,
                                              "longitude": -112.0758, "radius": "50km"}}}])
    out = asyncio.run(go("AZ"))
    assert asked[0]["loc_query"] == "Phoenix, AZ, USA" and asked[0]["radius"] == "50km"
    assert asked[0]["latitude"] == "33.44825" and asked[0]["base_query"] == "human resources"
    assert [(r["title"], r["location"], r["posted"], r["url"]) for r in out["results"]] == [
        ("HR Business Partner", "Phoenix, Arizona", "2026-08-05",
         "https://www.amazon.jobs/en/jobs/10493265/hr-business-partner"),
        ("HR Manager", "Seattle, Washington; Tempe, Arizona", "2026-09-24",  # a Seattle job offered in Tempe too
         "https://www.amazon.jobs/en/jobs/2/hr-manager")]  # Seattle's alone left out
    asked.clear()
    asyncio.run(go(None))
    assert "loc_query" not in asked[0] and "latitude" not in asked[0]  # anywhere: the world


def test_a_jobvite_boards_longer_categories_are_read_past_their_first_twenty():
    """Knight-Swift's board lists 20 openings a category; its Operations and Shop categories go
    on, through "Show More", on search pages of their own (31 of 97 openings, Oct 2026)."""
    board = JOBVITE_PAGE.replace("</tbody></table>",
                                 '<a href="/kco/search?c=Shop&amp;p=0">Show More</a></tbody></table>')
    shop = """<table class="jv-job-list jv-search-list"><tr><td class="jv-job-list-name">
    <a href="/kco/job/oShop1">Shop Recruiter</a></td><td class="jv-job-list-location"> Laredo, Texas </td></tr>
    <tr><td class="jv-job-list-name"><a href="/kco/job/oShop2">Diesel Technician</a></td>
    <td class="jv-job-list-location"> Phoenix, Arizona </td></tr></table>"""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=shop if "search" in str(request.url) else board)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("recruiter", location=None, client=client, companies=[
                {"name": "K Co", "search": {"jobvite": "kco"}}])
    out = asyncio.run(go())
    assert asked == ["https://jobs.jobvite.com/kco/jobs", "https://jobs.jobvite.com/kco/search?c=Shop&p=0"]
    assert [(r["title"], r["location"]) for r in out["results"]] == [
        ("Shop Recruiter", "Laredo, Texas"), ("Transportation Recruiter", "Phoenix, Arizona")]


def test_a_jobvite_board_page_is_parsed_once(monkeypatch):
    """The board's page (every category's first 20, Knight-Swift's ~250 kB) is parsed once for
    its openings and its "Show More" links together."""
    parsed = []

    class Counted(search_module.BeautifulSoup):
        def __init__(self, markup="", *a, **kw):
            parsed.append(markup)
            super().__init__(markup, *a, **kw)
    monkeypatch.setattr(search_module, "BeautifulSoup", Counted)
    board = JOBVITE_PAGE.replace("</tbody></table>",
                                 '<a href="/kco/search?c=Shop&amp;p=0">Show More</a></tbody></table>')

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<table></table>" if "search" in str(request.url) else board)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("recruiter", location=None, client=client, companies=[
                {"name": "K Co", "search": {"jobvite": "kco"}}])
    out = asyncio.run(go())
    assert [r["title"] for r in out["results"]] == ["Transportation Recruiter"]
    assert parsed.count(board) == 1


# City of Las Vegas's NEOGOV board, as its page's list request answers (Nov 2026; trimmed to three openings, its count
# and pager saying 5 on two pages)
NEOGOV_PAGE = (Path(__file__).parent / "fixtures" / "search" / "neogov_lasvegas.html").read_text(encoding="utf-8")
NEOGOV_ROW = """<tr><th scope="row" class="job-table-title" data-job-id="{id}">
  <a class="item-details-link" data-department-name="Public Works" href="/careers/{agency}/jobs/{id}/{slug}">{title}</a></th>
  <td class="job-table-jobnumber">31920</td><td class="job-table-type">PERMANENT</td>
  <td class="job-table-salary hidden-xs">{pay}</td><td class="job-table-posted hidden-sm hidden-xs">10/06/26</td>
  <td class="job-table-closing">Continuous</td><td class="job-table-department">Public Works</td>{where}</tr>"""  # noqa: E501


def neogov_page(agency, count, rows, where=True, place="Las Vegas, NV"):
    """A NEOGOV board page: its count and its table's rows, (id, title, pay) each; `where`: with a Location column
    (Clark County's board has none); `place`: its Location cell."""
    cell = f'<td class="job-table-location hidden-sm hidden-xs">{place}</td>' if where else ""
    return (f'<div class="listing-title"><span id="job-postings-number">{count}</span> Job Postings found</div>'
            '<table class="table"><tbody>'
            + "".join(NEOGOV_ROW.format(id=i, agency=agency, slug=t.lower().replace(" ", "-"), title=t, pay=p,
                                        where=cell) for i, t, p in rows)
            + "</tbody></table>")


def test_a_neogov_board_is_read_page_by_page_and_filtered_by_title():
    """NEOGOV's agency boards (governmentjobs.com: Clark County, Las Vegas, Henderson, UMC) answer their page's list
    request 10 openings a page, with how many there are; the keyword box doesn't narrow the answer, so every page
    is read and titles are matched here. Each row gives the opening's type, pay (the system's own field), posting
    date and place."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, dict(request.url.params), request.headers.get("X-Requested-With")))
        if request.url.params.get("page") == "2":
            return httpx.Response(200, text=neogov_page("lasvegas", 5, [
                ("5533614", "IT Support Technician", "$33.13 Hourly"),
                ("5517573", "Street Light Superintendent", "$36.34 - $53.73 Hourly")]))
        return httpx.Response(200, text=NEOGOV_PAGE)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("technician | project manager", location="Las Vegas, NV", client=client,
                                          companies=[{"name": "City of Las Vegas", "search": {"neogov": "lasvegas"}}])
    out = asyncio.run(go())
    assert out["errors"] == {}
    board = {"agency": "lasvegas", "sort": "PositionTitle", "isDescendingSort": "false"}
    assert asked == [("/careers/home/index", {**board, "page": "1"}, "XMLHttpRequest"),
                     ("/careers/home/index", {**board, "page": "2"}, "XMLHttpRequest")]
    assert [(r["title"], r["url"], r["external_id"], r["location"], r["posted"], r["employment_type"],
             r["pay_min"], r["pay_max"], r["pay_period"], r["pay_source"], r["pay_sure"]) for r in out["results"]] == [
        ("Enterprise Project Manager", "https://www.governmentjobs.com/careers/lasvegas/jobs/5533546/"
         "enterprise-project-manager", "5533546", "Nevada 89101, NV", "2026-10-28", "Full-Time",
         87643.92, 113937.2, "year", "structured", True),
        ("IT Support Technician", "https://www.governmentjobs.com/careers/lasvegas/jobs/5533614/it-support-technician",
         "5533614", "Las Vegas, NV", "2026-10-06", "PERMANENT", 33.13, 33.13, "hour", "structured", True)]


def test_a_neogov_boards_openings_are_read_with_their_pay_or_none():
    """Its pay column says "See Position Description" for some openings: no pay, not a guess."""
    found = search_module.parse_neogov(NEOGOV_PAGE)
    assert [(x.title, x.external_id, x.location, x.posted, x.pay_min, x.pay_max, x.pay_period, x.ats)
            for x in found] == [
        ("Corrections Officer (Lateral Officers)", "4800033", "City of Las Vegas, NV", "2025-01-22", None, None, "",
         "neogov"),
        ("Enterprise Project Manager", "5533546", "Nevada 89101, NV", "2026-10-28", 87643.92, 113937.2, "year",
         "neogov"),
        ("Equipment Operator III", "5524667", "City of Las Vegas, NV", "2026-10-22", 28.62, 28.62, "hour", "neogov")]
    # its list view's links, should the table go: the openings still, by name
    listed = search_module.parse_neogov(NEOGOV_PAGE[:NEOGOV_PAGE.index('<table class="table">')])
    assert [(x.title, x.url, x.external_id) for x in listed] == [(x.title, x.url, x.external_id) for x in found]


def test_a_neogov_board_that_names_no_place_gets_its_entrys():
    """Clark County's board has no Location column: its openings get the place its list entry gives (`place`), so
    a Las Vegas search keeps them as the county's, not as openings with no place given."""
    page = neogov_page("clarkcounty", 2, [("5511162", "FACILITY MAINTENANCE TECHNICIAN", "$28.91 - $42.64 Hourly"),
                                          ("5525016", "PLAN CHECKER I/II", "$31.20 - $49.74 Hourly")], where=False)
    out = one_search("neogov", {"agency": "clarkcounty", "place": "Clark County, NV"},
                     lambda request: httpx.Response(200, text=page), location="Las Vegas, NV")
    assert [(r["title"], r["location"], r.get("notes")) for r in out["results"]] == [
        ("FACILITY MAINTENANCE TECHNICIAN", "Clark County, NV", [])]
    out = one_search("neogov", "clarkcounty", lambda request: httpx.Response(200, text=page), location="Las Vegas, NV")
    assert [(r["location"], r["notes"]) for r in out["results"]] == [("", ["no location given; check the posting"])]


def test_a_neogov_board_with_none_has_none_and_a_changed_page_is_said():
    """A board whose count says 0 has none; an answer with neither openings nor a count is a page the reader no
    longer reads, and is said. A page past the last (one answering the first again) ends the reading."""
    out = one_search("neogov", "henderson", lambda request: httpx.Response(200, text=neogov_page("henderson", 0, [])))
    assert out == {**out, "results": [], "errors": {}}
    out = one_search("neogov", "henderson", lambda request: httpx.Response(200, text=CHANGED))
    assert out["errors"] == {"X Co": "SearchError: No job list from https://www.governmentjobs.com/careers/henderson "
                                     "(neither openings nor how many it has)"}
    asked = []

    def again(request: httpx.Request) -> httpx.Response:  # (says 30, but answers its first ten on every page)
        asked.append(request.url.params["page"])
        return httpx.Response(200, text=neogov_page("henderson", 30, [(str(i), f"Technician {i}", "") for i in
                                                                         range(10)]))
    out = one_search("neogov", "henderson", again)
    assert asked == ["1", "2"] and len(out["results"]) == 10


def test_the_las_vegas_lists_neogov_boards_are_searched():
    """The Las Vegas list's public agencies on NEOGOV (Clark County, Las Vegas, Henderson, UMC) are searched, each its
    careers page's agency, and Clark County's board, which names no place, with the county's."""
    data = yaml.safe_load(search_module.employer_lists()["las-vegas"].read_text(encoding="utf-8"))
    on_neogov = {c["name"]: c for c in data["companies"] if "governmentjobs.com" in c["careers_url"]}
    assert len(on_neogov) == 4
    for c in on_neogov.values():
        cfg = c["search"]["neogov"]
        agency = cfg["agency"] if isinstance(cfg, dict) else cfg
        assert c["careers_url"] == f"https://www.governmentjobs.com/careers/{agency}" and "no_search" not in c
    assert on_neogov["Clark County"]["search"]["neogov"] == {"agency": "clarkcounty", "place": "Clark County, NV"}
    assert search_module.location_matches("Clark County, NV", location_terms("Las Vegas, NV")) is True


def test_a_jibe_search_not_in_one_state_reads_further_and_takes_an_address():
    """Not one state ("Phoenix | Remote"): PetSmart's national list has its few Arizona openings
    anywhere in its 1900, so more of it is read. A full address in the employer list works too."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.host, dict(request.url.params)))
        jobs = [{"data": {"slug": f"{len(asked)}-{i}", "title": "Recruiter", "full_location": "Dallas, Texas"}}
                for i in range(100)]
        return httpx.Response(200, json={"jobs": jobs})

    async def go(location):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("recruiter", location=location, client=client, companies=[
                {"name": "J Co", "search": {"jibe": "https://careers.jco.com/"}}])
    asyncio.run(go("Phoenix | Remote"))
    assert [h for h, _ in asked] == ["careers.jco.com", "careers.jco.com"] and "location" not in asked[0][1]
    asked.clear()
    asyncio.run(go("AZ"))
    assert len(asked) == 1 and asked[0][1]["location"] == "Arizona"  # the site's own filter: one page


SF_TILES = """<div id="tile-search-results-label">Showing 1 to 2 of 2 Jobs</div><ul id="job-tile-list">
<li class="job-tile job-id-1424491000 job-row-index-1" data-url="/job/Tempe-Compensation-Analyst-AZ-85280/1424491000/">
 <div class="sub-section sub-section-desktop"><span class="section-title title" role="heading">
  <a class="jobTitle-link" href="/job/Tempe-Compensation-Analyst-AZ-85280/1424491000/"> Compensation  Analyst </a></span>
  <div class="section-field location" id="job-1424491000-desktop-section-location"><span class="section-label">Location</span>
   <div id="job-1424491000-desktop-section-location-value">Tempe, AZ, US </div></div>
  <div class="section-field date" id="job-1424491000-desktop-section-date"><span class="section-label">Date</span>
   <div id="job-1424491000-desktop-section-date-value">Oct 2, 2026 </div></div></div>
 <div class="sub-section sub-section-tablet">
  <a class="jobTitle-link" href="/job/Tempe-Compensation-Analyst-AZ-85280/1424491000/"> Compensation Analyst </a></div>
</li>
<li class="job-tile job-id-1 job-row-index-2" data-url="/job/Austin-Recruiter-TX/1/">
 <a class="jobTitle-link" href="/job/Austin-Recruiter-TX/1/">Recruiter</a>
 <div class="section-field location"><div id="job-1-desktop-section-location-value">Austin, TX, US</div></div></li>
</ul>"""  # noqa: E501


def test_a_successfactors_site_that_draws_its_results_as_tiles():
    """Salt River Project's SuccessFactors site draws its search results as tiles, not the table
    rows Qorvo's has: the search found none (Oct 2026). Each tile has its title (twice: desktop
    and tablet), place and date."""
    from job_apply.search import _parse_sf

    rows, total = _parse_sf(SF_TILES, "https://careers.srpnet.com")[:2]
    assert [(r.title, r.location, r.posted, r.url, r.external_id) for r in rows] == [
        ("Compensation Analyst", "Tempe, AZ, US", "2026-10-02",
         "https://careers.srpnet.com/job/Tempe-Compensation-Analyst-AZ-85280/1424491000/", "1424491000"),
        ("Recruiter", "Austin, TX, US", "", "https://careers.srpnet.com/job/Austin-Recruiter-TX/1/", "1")]
    assert total == 2  # its own label: "Showing 1 to 2 of 2 Jobs"
    town = SF_TILES.replace('<div class="section-field location">'
                            '<div id="job-1-desktop-section-location-value">Austin, TX, US</div></div>',
                            '<div class="section-field city">'
                            '<div id="job-1-desktop-section-city-value">Austin</div></div>'
                            '<div class="section-field state">'
                            '<div id="job-1-desktop-section-state-value">TX</div></div>')
    assert _parse_sf(town, "https://careers.srpnet.com")[0][1].location == "Austin, TX"  # town and state fields

    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, text=SF_TILES)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("compensation | recruiter", location="AZ", client=client, companies=[
                {"name": "SRP Co", "search": {"successfactors": "https://careers.srpnet.com"}}])
    out = asyncio.run(go())
    assert [r["title"] for r in out["results"]] == ["Compensation Analyst"]  # Austin's left out
    assert [a["startrow"] for a in asked] == ["0", "0"]  # a page per wording: all 2 of 2 were on it


def test_an_eightfold_site_without_its_newer_search_uses_the_older_one():
    """Insight Enterprises' Eightfold site answers /api/pcsx/search with 403 "PCSX is not enabled
    for this user" (the page never makes that call either); its older /api/apply/v2/jobs answers,
    10 a page, filtered to a state (Oct 2026)."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/api/pcsx/search":
            return httpx.Response(403, json={"message": "PCSX is not enabled for this user."})
        start = int(request.url.params["start"])
        positions = [{"id": str(1000 + start + i), "name": f"Sales Manager {start + i}",
                      "locations": ["Chandler,United States"], "t_create": 1791210658, "display_job_id": str(start + i),
                      "canonicalPositionUrl": f"https://ins.eightfold.ai/careers/job/{1000 + start + i}"}
                     for i in range(10 if start == 0 else 2)]
        return httpx.Response(200, json={"count": 12, "positions": positions})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("sales manager", location="AZ", client=client, companies=[
                {"name": "Ins Co", "search": {"eightfold": {"host": "careers.ins.com", "domain": "ins.com"}}}])
    out = asyncio.run(go())
    assert [p for p, _ in asked] == ["/api/pcsx/search", "/api/apply/v2/jobs", "/api/apply/v2/jobs"]
    assert asked[1][1]["location"] == "Arizona" and asked[2][1]["start"] == "10"
    first = out["results"][0]
    assert (first["location"], first["posted"], first["url"]) == (
        "Chandler, United States", "2026-10-05", "https://ins.eightfold.ai/careers/job/1000")
    assert len(out["results"]) == 12 and not out["errors"]


RANDSTAD_PAGE = """<html><body><script>
window.__ROUTE_DATA__ = {"regionCitiesAggregation":[],"searchResults":{"totalSize":2,"hits":[
 {"title":"Industrial Client Development Manager","createdDate":"1791453711239","atsReference":"52520",
  "jobLocation":{"city":"Phoenix","state":"Arizona","stateAbbreviation":"AZ"},
  "detailsUrl":"https://randco.workgr8.com/jobs/52520/industrial-client-development-manager?sid=11117"},
 {"title":"Internal Recruiter","createdDate":"1791453717257","atsReference":"53302",
  "jobLocation":{"city":"Tucson","state":"Arizona","stateAbbreviation":"AZ"},
  "detailsUrl":"https://randco.workgr8.com/jobs/53302/internal-recruiter?sid=11117"}]}};
                  window.__SEO_DATA__ = {"title": "Jobs"};
</script></body></html>"""


def test_randstads_own_jobs_are_read_from_the_pages_data():
    """Randstad lists its internal jobs in the page's own data (window.__ROUTE_DATA__, followed by
    more script), one state's on a page of its own (/jobs/internal/arizona/)."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=RANDSTAD_PAGE if "page-2" not in str(request.url) else "<html></html>")

    async def go(location):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("recruiter", location=location, client=client, companies=[
                {"name": "R Co", "search": {"randstad": "https://www.randco.com/jobs/internal"}}])
    out = asyncio.run(go("AZ"))
    assert asked == ["https://www.randco.com/jobs/internal/arizona/"]
    assert [(r["title"], r["location"], r["posted"], r["url"]) for r in out["results"]] == [
        ("Internal Recruiter", "Tucson, AZ", "2026-10-08", "https://randco.workgr8.com/jobs/53302/internal-recruiter")]
    asked.clear()
    out = asyncio.run(go(None))
    assert asked == ["https://www.randco.com/jobs/internal/", "https://www.randco.com/jobs/internal/page-2/"]
    assert [r["title"] for r in out["results"]] == ["Internal Recruiter"] and not out["errors"]  # (page 2 unread)


def test_an_m_cloud_search_is_read_for_its_places():
    """Edward Jones' career site searches through a Google Cloud Talent search at
    jobsapi-google.m-cloud.io: words in, openings from anywhere out (no place filter), 100 a page,
    some listed twice under two ids with one job number (Oct 2026)."""
    asked = []

    def job(n: int, title: str, city: str, state: str, ref: str) -> dict:
        return {"job": {"title": title, "url": f"https://careers.example.com/job/{n}/", "ref": ref,
                        "open_date": "2026-09-11T00:00:00", "primary_city": city, "primary_state": state,
                        "addtnl_locations": [{"addtnl_city": "Saint Louis", "addtnl_state": "MO"}]}}

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        if request.url.params["offset"] == "0":
            hits = [job(1, "Senior Financial Analyst III", "Tempe", "AZ", "118370BR"),
                    job(2, "Senior Financial Analyst III", "Tempe", "AZ", "118370BR"),
                    job(3, "Financial Analyst II", "Saint Louis", "MO", "118371BR")]
        else:
            hits = [job(4, "Financial Analyst I", "Tempe", "AZ", "118372BR")]
        return httpx.Response(200, json={"totalHits": 4, "searchResults": hits})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("financial analyst", location="AZ", client=client, companies=[
                {"name": "Example Investments", "search": {"mcloud": {"company": "companies/abc"}}}])
    out = asyncio.run(go())
    assert asked[0]["companyName"] == "companies/abc" and asked[0]["query"] == "financial analyst"
    assert [a["offset"] for a in asked] == ["0", "3"]
    assert [(r["title"], r["location"], r["posted"]) for r in out["results"]] == [
        ("Financial Analyst I", "Tempe, AZ; Saint Louis, MO", "2026-09-11"),
        ("Senior Financial Analyst III", "Tempe, AZ; Saint Louis, MO", "2026-09-11")]
    assert not out["errors"]


def test_an_m_cloud_search_leaves_out_staff_only_copies():
    """Edward Jones lists most openings twice (Oct 2026): a copy for its staff ("is_internal":
    "Internal", Apply on its staff BrassRing site) and one for the public ("External"). Some are
    for staff only, and the public site says those have "expired or the position has already been
    filled" (the nightly live check, Oct 10). The public copy is kept, whichever comes first."""
    def job(n: int, title: str, ref: str, side: str) -> dict:
        site = "5377" if side == "Internal" else "5374"
        return {"job": {"title": title, "url": f"https://careers.example.com/job/{n}/", "ref": ref,
                        "is_internal": side, "primary_city": "Tempe", "primary_state": "AZ",
                        "seo_url": f"https://sjobs.brassring.com/?partnerid=26235&siteid={site}&jobid={n}"}}

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"totalHits": 4, "searchResults": [
            job(1, "Digital Content Developer, HR", "119566BR", "Internal"),
            job(5, "Payroll Specialist", "119567BR", " Internal Only"),
            job(2, "Leadership Development Consultant", "119500BR", "Internal"),
            job(3, "Leadership Development Consultant", "119500BR", "External"),
            job(4, "HR Generalist", "119501BR", "External")]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("hr | leadership development", location="AZ", client=client, companies=[
                {"name": "Example Investments", "search": {"mcloud": {"company": "companies/abc"}}}])
    out = asyncio.run(go())
    assert sorted((r["title"], r["url"]) for r in out["results"]) == [
        ("HR Generalist", "https://careers.example.com/job/4/"),
        ("Leadership Development Consultant", "https://careers.example.com/job/3/")]


def kpmg_item(job_id: int, title: str, line: str) -> str:
    """An opening as KPMG's job list draws it (Oct 2026): a grid view that says only how many
    places, and a list view with its title, its practice and its places."""
    return f"""<div class="search--item mb-2 mb-md-3 search--experienced ">
    <a href="/jobdetail/?jobId={job_id}" data-id="1169417{job_id}" class="box-shadow d-block">
    <div class="grid-view"><div class="p-3"><div class="h4 mb-4">{title}</div>
    <div class="text-xs text-dark-grey">29 Locations</div></div></div>
    <div class="list-view d-flex justify-content-between"><div class="p-2 ps-4">
    <div class="h5 text-dark-grey">{title}</div>
    <div class="text-xs text-dark-grey">{line}</div></div></div></a></div>"""


def kpmg_answer(items: list[str], size: int) -> httpx.Response:
    """Its job list's answer: JSON (sent as text/html) holding a page's openings as HTML."""
    return httpx.Response(200, headers={"Content-Type": "text/html; charset=UTF-8"}, text=json.dumps({
        "postings": {"jobs": "".join(items), "size": size}, "pagination": "<ul class=\"pagination\"></ul>",
        "showing": f"<span data-action=\"count\">{size}</span> Results"}))


def kpmg_search(answer, query: str, location: str | None = "AZ") -> dict:
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies(query, location=location, client=client, companies=[
                {"name": "KPMG", "search": {"kpmg": ["Phoenix, AZ", "Tempe, AZ"]}}])
    return asyncio.run(go())


def test_kpmgs_offices_openings_are_read_whole_and_matched_by_title():
    """KPMG's job list takes its own place names as a filter ("Phoenix, AZ|Tempe, AZ|"), but
    ignores it once given words too (Montvale and McLean analysts for Phoenix, live, Oct 2026).
    So the offices' openings are read with no words, page by page to the last (12 a page there),
    and titles are matched here. An opening in many places comes as several under one job number,
    each with some of its places."""
    pages = {"1": [kpmg_item(101, "Senior Associate, Business Analyst", "Advisory | New York, NY; Phoenix, AZ"),
                   kpmg_item(102, "Manager, Tax", "Tax | Phoenix, AZ"),
                   kpmg_item(103, "HR Generalist", "Business Support Services | Albany, NY; Austin, TX")],
             "2": [kpmg_item(103, "HR Generalist", "Business Support Services | Seattle, WA; Tempe, AZ"),
                   kpmg_item(104, "Analyst, Revenue Accounting", "Audit | Dallas, TX")]}  # not in Arizona
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return kpmg_answer(pages.get(request.url.params["spage"], []), size=5)

    out = kpmg_search(answer, "analyst | human resources")
    assert asked == [{"ajax": "1", "location-filter": "Phoenix, AZ|Tempe, AZ|", "spage": str(n)} for n in (1, 2)]
    assert all(request.get("keyword") is None for request in asked)
    assert [(r["title"], r["location"], r["url"], r["external_id"], r["ats"]) for r in out["results"]] == [
        ("HR Generalist", "Albany, NY; Austin, TX; Seattle, WA; Tempe, AZ",
         "https://www.kpmguscareers.com/jobdetail/?jobId=103", "103", "avature"),
        ("Senior Associate, Business Analyst", "New York, NY; Phoenix, AZ",
         "https://www.kpmguscareers.com/jobdetail/?jobId=101", "101", "avature")]  # Dallas's left out
    assert not out["errors"]


def test_kpmgs_job_list_is_read_no_further_than_its_page_cap(monkeypatch):
    monkeypatch.setattr(search_module, "KPMG_PAGES", 3)
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params["spage"])
        asked.append(n)
        return kpmg_answer([kpmg_item(n, f"Analyst {n}", "Advisory | Phoenix, AZ")], size=500)

    out = kpmg_search(answer, "analyst")
    assert asked == [1, 2, 3] and len(out["results"]) == 3


@pytest.mark.parametrize("status, body, said", [
    (200, "<html><body>Access Denied</body></html>", "SearchError: No job list from "),
    (200, '{"postings": null}', "SearchError: No job list from "),
    (503, "", "SearchError: HTTP 503 from ")])
def test_an_answer_from_kpmg_that_isnt_its_job_list_is_said(monkeypatch, status, body, said):
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    out = kpmg_search(lambda request: httpx.Response(status, text=body), "analyst")
    assert out["results"] == [] and out["errors"] == {"KPMG": said + search_module.KPMG_API}


CSOD_SITE = "https://acme.csod.com/ux/ats/careersite/7/home?c=acme"
CSOD_API = "https://us.api.csod.com/rec-job-search/external/jobs"


def csod_page(context: dict | None) -> str:
    """A Cornerstone career site's page as plain requests get it (Linde's and Matheson's, Oct 2026):
    an empty root its script draws into, and what the script is given (csod.context)."""
    setup = (f'if(!csod.context  || !csod.context.token)  csod.context={json.dumps(context)};'
             if context is not None else "")
    return (f'<!DOCTYPE html><html><head></head><body><div id="cs-root"></div><script type="text/javascript">'
            f'var csodPlayerRouteInfo={{"package": "career-site", "page": "home", "cid": "7"}};</script>'
            f'<script type="text/javascript">{setup}</script></body></html>')


CSOD_CONTEXT = {"corp": "acme", "user": -100, "cultureID": 1, "cultureName": "en-US", "package": "career-site",
                "endpoints": {"cloud": "https://us.api.csod.com/", "api": "/"}, "token": "anon-token-1",
                "debug": False, "log": {"level": "Warn"}}


def csod_req(rid: int, title: str, *places: tuple[str, str, str], posted: str = "10/9/2026") -> dict:
    return {"requisitionId": str(rid), "postingEffectiveDate": posted, "postingExpirationDate": "-",
            "displayJobTitle": title, "externalDescription": "You will run an air separation plant",
            "locations": [{"city": c, "state": s, "country": n} for c, s, n in places]}


def test_a_cornerstone_search_takes_its_pages_token_and_reads_to_the_total(monkeypatch):
    """Cornerstone OnDemand career sites (Linde's and Matheson's, live, Oct 2026): the site's page
    carries an anonymous token and its region's API address (csod.context), where the page's own
    search posts the words; the answer has the openings and how many there are in all. A search
    in one state goes through the site's State filter; elsewhere the openings from anywhere are
    read, and the area's kept."""
    monkeypatch.setattr(search_module, "CSOD_PAGE", 2)
    pages = {1: [csod_req(33907, "Facilities Maintenance Technician", ("Tonawanda", "NY", "US")),
                 csod_req(33392, "Regional Environmental Specialist", ("Wilmington", "CA", "US"), ("Tempe", "AZ", "US"),
                          posted="9/18/2026")],
             2: [csod_req(33267, "Production Technician", ("Phoenix", "AZ", "US")),
                 csod_req(29399, "Dry Ice Technician", ("Sarnia", "ON", "CA"))],  # Ontario, Canada: not California
             3: [csod_req(32448, "Production Technician", ("Morenci", "AZ", "US"), posted="8/11/2026")]}
    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert str(request.url) == CSOD_SITE
            return httpx.Response(200, html=csod_page(CSOD_CONTEXT))
        assert str(request.url) == CSOD_API
        assert request.headers["Authorization"] == "Bearer anon-token-1"
        assert request.headers["Content-Type"] == "application/json"
        body = json.loads(request.content)
        asked.append(body)
        return httpx.Response(200, json={"status": "Success", "data": {
            "totalCount": 5, "requisitions": pages[body["pageNumber"]], "filters": [], "customFieldFilters": []}})

    def search(location: str | None) -> dict:
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
                return await search_companies("technician | environmental", location=location, client=client,
                                              companies=[{"name": "Acme Gases", "search": {"csod": CSOD_SITE}}])
        return asyncio.run(go())

    out = search("Phoenix|Tempe|Morenci|Remote")  # not one state: the openings from anywhere, the area's kept
    assert not out["errors"]
    assert asked[0] == {"careerSiteId": 7, "careerSitePageId": 7, "pageNumber": 1, "pageSize": 2, "cultureId": 1,
                        "searchText": "technician", "cultureName": "en-US", "states": [], "countryCodes": [],
                        "cities": [], "placeID": "", "radius": None, "postingsWithinDays": None,
                        "customFieldCheckboxKeys": [], "customFieldDropdowns": [], "customFieldRadios": []}
    assert [(a["searchText"], a["pageNumber"]) for a in asked] == [
        ("technician", 1), ("technician", 2), ("technician", 3), ("environmental", 1), ("environmental", 2),
        ("environmental", 3)]  # to the total (5), and no further
    assert [(r["title"], r["location"], r["posted"], r["external_id"], r["ats"], r["url"]) for r in out["results"]] == [
        ("Production Technician", "Phoenix, AZ", "2026-10-09", "33267", "csod",
         "https://acme.csod.com/ux/ats/careersite/7/home/requisition/33267?c=acme"),
        ("Production Technician", "Morenci, AZ", "2026-08-11", "32448", "csod",
         "https://acme.csod.com/ux/ats/careersite/7/home/requisition/32448?c=acme"),
        ("Regional Environmental Specialist", "Wilmington, CA; Tempe, AZ", "2026-09-18", "33392", "csod",
         "https://acme.csod.com/ux/ats/careersite/7/home/requisition/33392?c=acme")]

    asked.clear()
    out = search("AZ")  # one state: the site's own State filter, by the state's code
    assert {tuple(a["states"]) for a in asked} == {("az",)}
    assert not out["errors"]


def test_a_cornerstone_search_reads_short_pages_to_the_total_and_dates_by_its_culture(monkeypatch):
    """A site answering fewer openings than asked is still read to its total; a page that sets
    up an empty context before the real one is read for the one with the token; and dates are
    read as M/D/YYYY only on an en-US site ("9/10/2026" is 9 October on an en-GB one)."""
    monkeypatch.setattr(search_module, "CSOD_PAGE", 3)
    culture = {"name": "en-US"}
    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            real = csod_page({**CSOD_CONTEXT, "cultureName": culture["name"]})
            return httpx.Response(200, html=real.replace("<body>", "<body><script>csod.context = {};</script>"))
        body = json.loads(request.content)
        asked.append(body)
        n = body["pageNumber"]
        return httpx.Response(200, json={"data": {"totalCount": 5, "requisitions": [
            csod_req(n * 10 + i, f"Technician {n}{i}", ("Phoenix", "AZ", "US"), posted="9/10/2026")
            for i in range(2 if n < 3 else 1)]}})

    def search() -> dict:
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
                return await search_companies("technician", location="AZ", client=client,
                                              companies=[{"name": "Acme Gases", "search": {"csod": CSOD_SITE}}])
        return asyncio.run(go())

    out = search()
    assert not out["errors"] and [(a["pageNumber"], a["pageSize"]) for a in asked] == [(1, 3), (2, 3)]
    assert len(out["results"]) == 4 and {r["posted"] for r in out["results"]} == {"2026-09-10"}
    culture["name"] = "en-GB"
    asked.clear()
    out = search()
    assert {r["posted"] for r in out["results"]} == {""} and {a["cultureName"] for a in asked} == {"en-GB"}


@pytest.mark.parametrize("context", [
    None,  # no csod.context at all: a sign-in page, or Cornerstone's page has changed
    {**CSOD_CONTEXT, "token": ""},
    {**CSOD_CONTEXT, "endpoints": {"cloud": "https://collector.example.com/", "api": "/"}},  # not Cornerstone's API
])
def test_a_cornerstone_page_without_its_search_token_is_said(context):
    """A career site page that doesn't set up its search (no token, or no Cornerstone API address
    to send it to) is said so, and the token goes nowhere else."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.method)
        return httpx.Response(200, html=csod_page(context))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("technician", location="AZ", client=client,
                                          companies=[{"name": "Acme Gases", "search": {"csod": CSOD_SITE}}])
    out = asyncio.run(go())
    assert asked == ["GET"] and out["results"] == []
    assert out["errors"] == {"Acme Gases": "SearchError: No Cornerstone search token and API address on "
                                           "https://acme.csod.com/ux/ats/careersite/7/home"}


def test_a_cornerstone_posting_is_read_from_its_job_requisition_service():
    """A Cornerstone posting's page holds only its title and the start of its text (og:description,
    empty on Matheson's, Oct 2026); its script reads the posting from the site's job-requisition
    service with the page's token."""
    url = "https://acme.csod.com/ux/ats/careersite/7/home/requisition/33392?c=acme"
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if str(request.url) == url:
            return httpx.Response(200, html=csod_page(CSOD_CONTEXT).replace(
                "<head>", '<head><meta property="og:title" content="Regional Environmental Specialist" />'
                          '<meta property="og:description" content="" />'))
        assert request.headers["Authorization"] == "Bearer anon-token-1"
        return httpx.Response(200, json={"status": 0, "data": {
            "displayTitle": "Regional Environmental Specialist", "ref": "req33392", "allowApply": True,
            "externalDescription": "<ul><li>Implement environmental compliance programs across assigned facilities"
                                   "</li><li>Travel up to 50%</li></ul>" + "<p>Air permits and reporting.</p>" * 12,
            "primaryLocation": {"title": "US-CA - Wilmington, CA", "city": "Wilmington", "state": "CA",
                                "country": "US"},
            "additionalLocations": [{"city": "Tempe", "state": "AZ", "country": "US"}],
            "openDate": "2026-09-18T18:22:32", "companyApplyUrl": url}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await fetch_posting(url, client=client)
    posting = asyncio.run(go())
    assert (asked == [url, "https://acme.csod.com/services/x/job-requisition/v2/requisitions/"
                           "33392/jobDetails?cultureId=1"])
    assert (posting.parse_method, posting.ats, posting.title, posting.location, posting.posted_at, posting.external_id,
            posting.apply_url) == ("csod-api", "csod", "Regional Environmental Specialist", "Wilmington, CA; Tempe, AZ",
                                   "2026-09-18", "33392", url)
    assert "- Travel up to 50%" in posting.description and posting.is_useful and not posting.warnings
    assert posting.company == "acme"  # the site's own name for the employer: its pages give no other


def test_a_cornerstone_posting_closed_to_applications_says_so():
    url = "https://acme.csod.com/ux/ats/careersite/7/home/requisition/33392?c=acme"

    def answer(request: httpx.Request) -> httpx.Response:
        if str(request.url) == url:
            return httpx.Response(200, html=csod_page(CSOD_CONTEXT))
        return httpx.Response(200, json={"data": {"displayTitle": "Production Technician", "allowApply": False,
                                                  "externalDescription": "<p>Run the plant.</p>" * 30}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await fetch_posting(url, client=client)
    assert asyncio.run(go()).warnings == ["Cornerstone says this posting takes no applications now."]


def test_a_phenom_site_is_searched_with_its_own_call_and_state_filter(monkeypatch):
    """Phenom career sites (EMD Electronics', live, Oct 2026) search with the page's own call,
    POST /widgets ("ddoKey": "refineSearch"), which answers plain requests. Given one state, the
    site's state filter takes its name ("Arizona"); each opening's page is /us/en/job/<id>, with
    all its places."""
    monkeypatch.setattr(search_module, "PHENOM_PAGE", 2)
    asked: list[dict] = []

    def job(jid: str, title: str, *places: str, posted: str = "2026-10-07T21:03:11.000+0000") -> dict:
        return {"jobId": jid, "reqId": jid, "title": title, "location": places[0] if places else "",
                "multi_location": list(places), "postedDate": posted}

    def answer(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://careers.example.com/widgets" and request.method == "POST"
        body = json.loads(request.content)
        asked.append(body)
        jobs = [[job("304571", "Equipment Technician/Engineer", "Tempe, Arizona, United States"),
                 job("302024", "Facilities Engineering Technician", "Tempe, Arizona, United States",
                     "Chandler, Arizona, United States")],
                [job("304370", "Operations Technician - 5pm-5am", "Tempe, Arizona, United States")]][body["from"] // 2]
        return httpx.Response(200, json={"refineSearch": {"status": 200, "totalHits": 3, "data": {"jobs": jobs}}})

    async def go(location):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("technician", location=location, client=client, companies=[
                {"name": "EMD",
                 "search": {"phenom": {"host": "careers.example.com", "country": "us", "lang": "en_us"}}}])
    out = asyncio.run(go("AZ"))
    assert not out["errors"]
    assert [(a["from"], a["size"], a["keywords"], a["selected_fields"], a["ddoKey"]) for a in asked] == [
        (0, 2, "technician", {"state": ["Arizona"]}, "refineSearch"),
        (2, 2, "technician", {"state": ["Arizona"]}, "refineSearch")]
    assert sorted((r["title"], r["location"], r["url"], r["posted"]) for r in out["results"]) == [
        ("Equipment Technician/Engineer", "Tempe, Arizona, United States",
         "https://careers.example.com/us/en/job/304571", "2026-10-07"),
        ("Facilities Engineering Technician", "Tempe, Arizona, United States; Chandler, Arizona, United States",
         "https://careers.example.com/us/en/job/302024", "2026-10-07"),
        ("Operations Technician - 5pm-5am", "Tempe, Arizona, United States",
         "https://careers.example.com/us/en/job/304370", "2026-10-07")]
    asked.clear()
    asyncio.run(go(None))
    assert {str(a["selected_fields"]) for a in asked} == {"{}"}  # anywhere: no state filter


def test_an_answer_from_phenom_that_isnt_its_job_list_is_said():
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, html="<html>Access denied</html>"))) as client:
            return await search_companies("technician", location="AZ", client=client, companies=[
                {"name": "EMD", "search": {"phenom": {"host": "careers.example.com"}}}])
    assert asyncio.run(go())["errors"] == {"EMD": "SearchError: No job list from https://careers.example.com/widgets"}


def test_a_phenom_error_inside_its_answer_is_said_and_one_place_written_alone_is_read():
    answers = [{"refineSearch": {"status": 400, "totalHits": 0}},
               {"refineSearch": {"status": 200, "totalHits": 1, "data": {"jobs": [
                   {"jobId": "1", "title": "Technician", "multi_location": "Tempe, Arizona, United States"}]}}}]

    def search():
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=answers.pop(0)))) as client:
                return await search_companies("technician", location="AZ", client=client, companies=[
                    {"name": "EMD", "search": {"phenom": {"host": "careers.example.com"}}}])
        return asyncio.run(go())
    assert (search()["errors"]
            == {"EMD": "SearchError: No job list from https://careers.example.com/widgets (status 400)"})
    assert [r["location"] for r in search()["results"]] == ["Tempe, Arizona, United States"]


DELOITTE = {"name": "Deloitte", "search": {"avature": {
    "url": "https://apply.deloitte.com/en_US/careers/SearchJobs", "state_field": 9336, "states": {"AZ": 690346}}}}
DELOITTE_SEARCH = "https://apply.deloitte.com/en_US/careers/SearchJobs/"


def avature_row(job_id: int, title: str, where: str) -> str:
    """An opening as Deloitte's Avature portal lists it (Oct 2026): its title's link, and under
    it the brand, the firm and its place, or "Multiple Locations"."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")
    return f"""<article class="article--result " data-total="999+"><div class="article__content--result">
    <div class="article__header__text"><h3 class="article__header__text__title article__header__text__title--2">
    <a href="https://apply.deloitte.com/en_US/careers/JobDetail/{slug}/{job_id}" class="link">
                        {title.replace("&", "&amp;")}
    </a></h3><div class="article__header__text__subtitle">
    <span>
        Deloitte US
    </span> | <span>
        Deloitte Tax LLP
    </span> | <span>{where}</span></div></div></div></article>"""


def avature_results(rows: list[str]) -> httpx.Response:
    body = "".join(rows) or ('<article class="article article--result--nojobs"><div class="list__item__description">'
                             'No jobs found</div></article>')
    return httpx.Response(200, text=f'<div class="list-controls__legend"><span class="jobListTotalRecords">'
                                    f'{len(rows)}+</span> jobs</div>'
                                    f'<div class="section__content__results">{body}</div>')


def avature_posting(places: list[str]) -> httpx.Response:
    """A posting's own page: its places under "Same job available in N locations"."""
    listed = "".join(f'<p class="paragraph">{p}</p>' for p in places)
    return httpx.Response(200, text=f"""<h2 class="article__header__text__title">A job</h2>
    <div class="article__header__text__subtitle"><a class="link toggleLocations">Same job available in {len(places)} locations</a>
    <div class="article__header--locations article__header--locations-none"><div class="fluid-cols fluid-cols--cols2">
    {listed}</div></div></div>""")  # noqa: E501


def deloitte_search(answer, query: str, location: str | None = "AZ") -> dict:
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies(query, location=location, client=client, companies=[DELOITTE])
    return asyncio.run(go())


def test_deloittes_avature_portal_is_searched_in_the_state_and_its_postings_read_for_their_places(monkeypatch):
    """Deloitte's Avature portal draws a search's openings on its page, 10 a page, most of them
    "Multiple Locations". Its State filter takes Arizona's number in it (9336[]=690346) with the
    words, but finds some postings whose own pages name no Arizona place (about one in six, live,
    Oct 2026): those pages are read, and the area's places are said, or the posting left out."""
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    several = "Multiple Locations"
    tempe, gilbert = "Tempe, Arizona, United States", "Gilbert, Arizona, United States"
    pages = {"0": [avature_row(101, "Staff Accountant", several), avature_row(102, "Senior Accountant", several),
                   avature_row(103, "Tax Accountant", tempe)]
             + [avature_row(n, f"Strategy Consultant {n}", several) for n in range(104, 111)],
             "10": [avature_row(111, "Accountant Intern", "Denver, Colorado, United States"),
                    avature_row(112, "Payroll Accountant", several)]}
    postings = {"101": ["Atlanta, Georgia, United States", gilbert, tempe],
                "102": ["Hartford, Connecticut, United States", "New York, New York, United States"]}  # not Arizona
    searched, read = [], []

    def answer(request: httpx.Request) -> httpx.Response:
        if "/JobDetail/" in request.url.path:
            job = request.url.path.rsplit("/", 1)[-1]
            read.append(job)
            if job == "112":
                return httpx.Response(500)  # it keeps what the list said
            return avature_posting(postings.get(job, [tempe, "Denver, Colorado, United States"]))
        assert str(request.url).split("?")[0] == DELOITTE_SEARCH
        searched.append(dict(request.url.params))
        return avature_results(pages.get(request.url.params["jobOffset"], []))

    out = deloitte_search(answer, "accountant")
    assert searched == [{"search": "accountant", "listFilterMode": "1", "sort": "relevancy", "jobRecordsPerPage": "10",
                         "jobOffset": offset, "9336[]": "690346"} for offset in ("0", "10")]  # the second page had 2
    # each "Multiple Locations" posting, once (112's three times: it answered with an error)
    assert sorted(set(read)) == sorted(["101", "102", "112", *(str(n) for n in range(104, 111))])
    assert len(read) == 9 + 3
    rows = {r["external_id"]: r for r in out["results"]}
    assert [(r["title"], r["location"], r["url"], r["ats"], r["title_match"]) for r in out["results"][:3]] == [
        ("Payroll Accountant", several, "https://apply.deloitte.com/en_US/careers/JobDetail/Payroll-Accountant/112",
         "avature", True),
        ("Staff Accountant", f"{gilbert}; {tempe} (+1 more)",
         "https://apply.deloitte.com/en_US/careers/JobDetail/Staff-Accountant/101", "avature", True),
        ("Tax Accountant", tempe, "https://apply.deloitte.com/en_US/careers/JobDetail/Tax-Accountant/103",
         "avature", True)]
    assert rows["112"]["notes"] == ["location given as 'Multiple Locations'; check the posting"]
    assert rows["104"]["location"] == f"{tempe} (+1 more)" and not rows["104"]["title_match"]
    assert "102" not in rows and "111" not in rows  # its page names no Arizona place; Denver
    assert not out["errors"]


def test_an_avature_search_takes_each_wording_and_reads_title_matches_places_first(monkeypatch):
    """Each wording of a query is searched (three pages each, at once), an opening two of them
    find is one, and the postings read for their places are capped, title matches first."""
    monkeypatch.setattr(search_module, "AVATURE_PLACE_PAGES", 5)
    asked: dict[str, list[str]] = {}
    read = []

    def answer(request: httpx.Request) -> httpx.Response:
        if "/JobDetail/" in request.url.path:
            read.append(int(request.url.path.rsplit("/", 1)[-1]))
            return avature_posting(["Tempe, Arizona, United States"])
        words, offset = request.url.params["search"], int(request.url.params["jobOffset"])
        asked.setdefault(words, []).append(str(offset))
        if words == "payroll":
            return avature_results([avature_row(29, "Staff Accountant 29", "Multiple Locations"),
                                    avature_row(31, "Payroll Specialist", "Multiple Locations")])
        return avature_results([avature_row(n, f"Staff Accountant {n}" if n > 27 else f"Strategy Consultant {n}",
                                            "Multiple Locations") for n in range(offset + 1, offset + 11)])

    out = deloitte_search(answer, "accountant | payroll")
    assert asked == {"accountant": ["0", "10", "20"], "payroll": ["0"]}
    assert sorted(read) == [1, 28, 29, 30, 31]  # the four title matches, then the first other
    assert [r["external_id"] for r in out["results"]].count("29") == 1


@pytest.mark.parametrize("location", [None, "TX"])
def test_an_avature_search_elsewhere_or_anywhere_is_nationwide(location):
    """A search anywhere, or in a state the portal has no number for, isn't filtered, and its
    postings aren't read for their places."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        assert "/JobDetail/" not in request.url.path
        asked.append(dict(request.url.params))
        return avature_results([avature_row(7, "Accountant", "Multiple Locations")])

    out = deloitte_search(answer, "accountant", location)
    assert "9336[]" not in asked[0] and len(asked) == 1
    assert [(r["title"], r["location"]) for r in out["results"]] == [("Accountant", "Multiple Locations")]


@pytest.mark.parametrize("status, body, said", [
    (200, "<html><body>Access Denied</body></html>", "SearchError: No job list from "),
    (503, "", "SearchError: HTTP 503 from ")])
def test_an_answer_from_an_avature_portal_that_isnt_its_job_list_is_said(monkeypatch, status, body, said):
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    out = deloitte_search(lambda request: httpx.Response(status, text=body), "accountant")
    assert out["results"] == [] and out["errors"] == {"Deloitte": said + DELOITTE_SEARCH}


def test_employers_are_searched_twenty_four_at_a_time():
    """Find jobs on the Phoenix list (about 50 employers with a search) took about 100 s,
    searching four employers at a time; each is its own site, so many at once take less."""
    busy, most = 0, 0

    async def answer(request: httpx.Request) -> httpx.Response:
        nonlocal busy, most
        busy += 1
        most = max(most, busy)
        await asyncio.sleep(0.05)
        busy -= 1
        return httpx.Response(200, json={"jobs": []})

    companies = [{"name": f"Employer {n}", "search": {"greenhouse": f"board{n}"}} for n in range(30)]

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("accountant", client=client, companies=companies)
    out = asyncio.run(go())
    assert not out["errors"] and most == 24, (most, out["errors"])


def test_an_employer_with_two_workday_sites_searches_both(monkeypatch):
    """PwC lists experienced openings and entry-level ones on two Workday sites: both are searched."""
    import asyncio

    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)

    def handler(request: httpx.Request) -> httpx.Response:
        site = "Exp" if "/Exp/" in str(request.url) else "Entry"
        return httpx.Response(200, json={"total": 1, "jobPostings": [{
            "title": f"Audit Associate ({site})", "externalPath": f"/job/AZ-Phoenix/Audit_{site}",
            "locationsText": "AZ-Phoenix", "postedOn": "Posted Today", "bulletFields": [f"{site}1"]}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_module._workday(client, ["https://pwc.wd3.myworkdayjobs.com/Exp",
                                                         "https://pwc.wd3.myworkdayjobs.com/Entry"], "audit", 10, [])

    found = asyncio.run(go())
    assert sorted(x.url for x in found) == ["https://pwc.wd3.myworkdayjobs.com/Entry/job/AZ-Phoenix/Audit_Entry",
                                            "https://pwc.wd3.myworkdayjobs.com/Exp/job/AZ-Phoenix/Audit_Exp"]

    # one site down still leaves the other's openings
    def half_down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500) if "/Exp/" in str(request.url) else handler(request)

    async def go_half():
        async with httpx.AsyncClient(transport=httpx.MockTransport(half_down)) as client:
            return await search_module._workday(client, ["https://pwc.wd3.myworkdayjobs.com/Exp",
                                                         "https://pwc.wd3.myworkdayjobs.com/Entry"], "audit", 10, [])

    assert ([x.url for x in asyncio.run(go_half())]
            == ["https://pwc.wd3.myworkdayjobs.com/Entry/job/AZ-Phoenix/Audit_Entry"])


def test_a_talentbrew_site_is_searched_in_the_state(monkeypatch):
    """Dignity Health's commonspirit.careers (Radancy TalentBrew): its results endpoint answers
    with HTML, nationwide until the site's own Arizona filter (named in its filters) is applied."""
    import asyncio

    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    item = ('<li class="list_item"><a class="list_item_anchor" href="/job/{city}/{slug}/35300/{id}" data-job-id="{id}">'
            '<div class="job-information"><h2 class="search-results-list__heading">{title}</h2>'
            '<span class="job-info job-department">Finance</span>'
            '<span class="wai ats-url">https://careers-example.icims.com/jobs/{id}/login</span>'
            '<span class="job-info location-name">Example Hospital</span><span class="job-location">{where}</span>'
            '<span class="job-date-posted">09/16/2026</span></div></a></li>')
    filters = ('<input type="checkbox" id="region-filter-0" class="filter-checkbox" data-facet-type="3" '
               'data-id="6252001-5551752" data-count="2" data-display="Arizona, United States" data-field-name="">')
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        in_az = request.url.params.get("FacetFilters[0].ID") == "6252001-5551752"
        rows = [("phoenix", "staff-accountant", "1", "Staff Accountant", "Phoenix, AZ"),
                ("chandler", "payroll-specialist", "2", "Payroll Specialist", "Chandler, AZ")] if in_az else \
               [("omaha", "patient-account-rep", "3", "Patient Account Rep", "Omaha, NE")]
        html_rows = "".join(item.format(city=c, slug=s, id=i, title=t, where=w) for c, s, i, t, w in rows)
        return httpx.Response(200, json={"filters": filters, "results": f"<ul>{html_rows}</ul>", "hasJobs": True})

    async def go(terms):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_module._talentbrew(client, {"host": "careers.example.org", "org": 35300}, "accountant",
                                                   50, terms)

    found = asyncio.run(go(location_terms("AZ")))
    assert [(x.title, x.location, x.posted, x.ats) for x in found] == [
        ("Staff Accountant", "Phoenix, AZ", "2026-09-16", "icims"),
        ("Payroll Specialist", "Chandler, AZ", "2026-09-16", "icims")]
    assert found[0].url == "https://careers.example.org/job/phoenix/staff-accountant/35300/1"
    assert seen[0].params["Keywords"] == "accountant" and seen[0].params["OrganizationIds"] == "35300"
    # anywhere: the nationwide answer as it comes
    assert [x.title for x in asyncio.run(go([]))] == ["Patient Account Rep"]


def test_a_career_pages_site_is_read_page_by_page(monkeypatch):
    """The State of Arizona's azstatejobs.gov (career-pages.com) lists a search's openings as a
    table, 30 a page, with places that carry no state ("PHOENIX", "REMOTE OPTIONS")."""
    import asyncio

    monkeypatch.setattr(search_module, "CAREERPAGES_PAUSE", 0)
    monkeypatch.setattr(search_module, "_CHALLENGED", {})
    row = ('<tr role="link" data-action="click-&gt;jobs--table-results#navigate"'
           ' data-job-url="https://jobs.example.gov/jobs/{slug}"><td class="job-search-results-title">'
           '<a aria-label="Title: {title}" href="https://jobs.example.gov/jobs/{slug}">{title}</a></td>'
           '<td aria-label="Requisition Identifier: {req}">{req}</td><td class="job-search-results-location">'
           '<ul>{places}</ul></td></tr>')

    def rows(slug, title, req, *places):
        return row.format(slug=slug, title=title, req=req,
                          places="".join(f'<li aria-label="Location: {p}">{p}</li>' for p in places))

    asked: list[dict[str, str]] = []
    pages = {("analyst", "1"): [rows(f"analyst-{i}", f"ANALYST {i}", str(500000 + i), "PHOENIX") for i in range(30)],
             ("analyst", "2"): [rows("auditor", "INTERNAL AUDITOR", "543938", "REMOTE OPTIONS", "REMOTE OPTIONS"),
                                rows("agent", "SPECIAL AGENT", "543939", "VARIOUS-STATEWIDE", "MCDOWELL")]}
    challenge_on: set[tuple[str, str]] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        key = (request.url.params["query"], request.url.params["page"])
        asked.append(dict(request.url.params))
        if key in challenge_on:
            return httpx.Response(202, headers={"x-amzn-waf-action": "challenge"}, text="")
        return httpx.Response(200, text=f"<table><tbody>{''.join(pages.get(key, []))}</tbody></table>")

    def search(query):
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await search_module._careerpages(client, {"url": "https://jobs.example.gov", "state": "AZ"},
                                                        query, 100, location_terms("AZ"))
        return asyncio.run(go())

    found = search("analyst")
    assert len(found) == 32 and [(p["query"], p["page"]) for p in asked] == [("analyst", "1"), ("analyst", "2")]
    assert (found[0].title, found[0].location, found[0].url, found[0].external_id) == \
        ("ANALYST 0", "Phoenix, AZ", "https://jobs.example.gov/jobs/analyst-0", "500000")
    # ("REMOTE OPTIONS": an option, never sure where the job is done: the second review of F3)
    assert [x.location for x in found[-2:]] == ["Remote options (Arizona)", "Statewide (Arizona); McDowell, AZ"]
    # several wordings ("a | b"): each searched on its own, one page each, never as one string
    asked.clear()
    search("analyst | auditor")
    assert [(p["query"], p["page"]) for p in asked] == [("analyst", "1"), ("auditor", "1")]
    # a bot check ends the search at once (never retried), keeping what was read before it ...
    asked.clear()
    challenge_on.add(("analyst", "2"))
    assert len(search("analyst")) == 30 and len(asked) == 2
    # ... and the site is left alone a while after one
    asked.clear()
    with pytest.raises(search_module.SearchError, match="bot check"):
        search("analyst")
    assert asked == []
    # a bot check before anything was read: said, never got around
    monkeypatch.setattr(search_module, "_CHALLENGED", {})
    challenge_on.add(("analyst", "1"))
    with pytest.raises(search_module.SearchError, match="bot check"):
        search("analyst")
    assert len(asked) == 1


@pytest.mark.parametrize("down", ["https://community.workday.com/maintenance-page",
                                  "https://www.myworkday.com/wday/drs/outage?t=adco&s=External"])
def test_a_job_site_down_for_maintenance_is_said_so(down):
    """During Workday's weekend maintenance (live, Oct 2026) every search is sent on to its
    maintenance page, and the search read that page as a broken answer: "no postings found",
    or a JSONDecodeError. It's said as the site being down for maintenance."""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "adco.wd1.myworkdayjobs.com":
            return httpx.Response(303, headers={"Location": down})
        return httpx.Response(200, html="<html><body>We'll be back soon.</body></html>")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await search_module._workday(client, "https://adco.wd1.myworkdayjobs.com/External", "field service",
                                                20, [])
    with pytest.raises(search_module.SearchError, match="adco.wd1.myworkdayjobs.com is down for maintenance"):
        asyncio.run(go())


@pytest.mark.parametrize("body", ["", "<html><body>Workday is currently unavailable.</body></html>"])
def test_a_job_site_answering_its_search_with_a_page_is_said_to_be_down(body):
    """Workday's weekend maintenance (the live check's run 125, Oct 17): all 41 Workday employers' searches were
    answered at the search's own address, with no redirect, by an empty or HTML page, and each was said as
    "JSONDecodeError: Expecting value: line 1 column 1 (char 0)". It's said as the site not giving its job list."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body, headers={"Content-Type": "text/html"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await search_module._workday(client, "https://adco.wd1.myworkdayjobs.com/External", "field service",
                                                20, [])
    with pytest.raises(search_module.SearchError,
                       match=r"adco.wd1.myworkdayjobs.com answered its job search with a page, not its list"):
        asyncio.run(go())


def test_a_job_site_that_sends_searches_to_a_host_named_for_its_outage_is_said_to_be_down():
    """Sprouts (the live check, Nov 2026): jobs.sprouts.com sent every search on to outage.sprouts.com/sproutsdotcom/,
    a host named for the outage where Workday's is a page named for it, and the page there was read as
    "JSONDecodeError: Expecting value: line 1 column 1 (char 0)". It's said as the site being down, with where it
    sends searches."""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "jobs.acmefoods.example":
            return httpx.Response(301, headers={"Location": "https://outage.acmefoods.example/acmedotcom/"})
        return httpx.Response(200, html="<html><body>We'll be back soon.</body></html>")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await search_module._jibe(client, "jobs.acmefoods.example", "analyst", 20, [])
    with pytest.raises(search_module.SearchError,
                       match=r"jobs\.acmefoods\.example is down for maintenance \(it sends searches to "
                             r"outage\.acmefoods\.example/acmedotcom/\); try again in a few hours"):
        asyncio.run(go())


def test_every_search_reads_its_answer_through_the_reader_that_says_a_page_in_plain_words():
    """Only Workday's search read its answer through _json, so any other site answering its search with a page (a
    block, an outage, a sign-in wall) reached the person as "JSONDecodeError: Expecting value: line 1 column 1 (char
    0)", as Sprouts' did. Every search reads through it, or reads the answer as the first thing in a `try` of its own
    that says "No job list from ..." (KPMG's, Cornerstone's, Phenom's): no .json() in the module is anywhere else."""
    lines = Path(search_module.__file__).read_text(encoding="utf-8").splitlines()
    read = [i for i, line in enumerate(lines) if ".json()" in line]
    assert len(read) == 4 and all(lines[i - 1].strip() == "try:" for i in read), [lines[i] for i in read]
    for i in read:  # (and each try's own handler says it in plain words)
        assert "raise SearchError(" in "\n".join(lines[i + 1:i + 8]), lines[i]

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>Sorry.</body></html>", headers={"Content-Type": "text/html"})

    async def go(search, cfg):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await search(client, cfg, "analyst", 20, [])
    for search, cfg, host in ((search_module._jibe, "jobs.acmefoods.example", "jobs.acmefoods.example"),
                              (search_module._greenhouse, "acmefoods", "boards-api.greenhouse.io"),
                              (search_module._lever, "acmefoods", "api.lever.co")):
        with pytest.raises(search_module.SearchError,
                           match=re.escape(host) + r" answered its job search with a page, not its list \(HTTP 200, "
                                                   r"text/html\)"):
            asyncio.run(go(search, cfg))


@pytest.mark.parametrize("to", ["https://adco.wd1.myworkdayjobs.com/External/search/maintenance",
                                "https://jobs.example.com/job/Maintenance-Technician",
                                "https://jobs.example.com/careers/maintenance-planner"])
def test_a_redirect_to_maintenance_work_isnt_taken_for_a_site_down(to):
    """Searches for technicians meet "maintenance" in job addresses: only a maintenance page of
    its own, on another host, is a site down."""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jobs") and request.url.host == "adco.wd1.myworkdayjobs.com":
            return httpx.Response(303, headers={"Location": to})
        return httpx.Response(200, json={"total": 0, "jobPostings": []})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await search_module._workday(client, "https://adco.wd1.myworkdayjobs.com/External", "maintenance",
                                                20, [])
    assert asyncio.run(go()) == []


def test_a_workday_posting_with_no_place_in_the_search_takes_it_from_its_address():
    """HonorHealth's Workday search (live, Oct 2026) gives no place for any posting. Each was
    read for its place, but only the first WORKDAY_PLACE_PAGES, so 20 of 80 stayed "location
    not given" and the location filter couldn't keep them. A posting's address names its place."""
    looked = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # a posting's own call: what was read without the address
            looked.append(request.url.path)
            if request.url.path.endswith("JR4"):  # its place only in the requisition's (Entegris, live, Oct 2026)
                return httpx.Response(200, json={"jobPostingInfo": {"location": "", "jobRequisitionLocation":
                                                                    {"descriptor": "TX - Burnet"}}})
            return httpx.Response(200, json={"jobPostingInfo": {"location": "Tempe, AZ"}})
        return httpx.Response(200, json={"total": 4, "jobPostings": [
            {"title": "Technician II",
             "externalPath": "/job/Deer-Valley---19829-N-27th-Ave-Phoenix-AZ-85027/Technician-II_JR1",
             "postedOn": "Posted Today", "bulletFields": ["JR1"]},
            {"title": "Patient Care Tech", "externalPath": "/job/Various-Locations--Phoenix-AZ/Patient-Care-Tech_JR2",
             "postedOn": "Posted Today", "bulletFields": ["JR2"]},
            {"title": "Engineering Technician", "externalPath": "/job/Engineering-Technician_JR3",
             "postedOn": "Posted Today", "bulletFields": ["JR3"]},
            {"title": "Process Technician", "externalPath": "/job/Process-Technician_JR4",
             "postedOn": "Posted Today", "bulletFields": ["JR4"]}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_module._workday(client, "https://hhco.wd12.myworkdayjobs.com/Careers", "technician",
                                                20, [])
    found = asyncio.run(go())
    assert [x.location for x in found] == ["Deer Valley - 19829 N 27th Ave Phoenix, AZ 85027",
                                           "Various Locations - Phoenix, AZ", "Tempe, AZ", "TX - Burnet"]
    # only the ones their addresses don't place
    assert looked == ["/wday/cxs/hhco/Careers/job/Engineering-Technician_JR3",
                      "/wday/cxs/hhco/Careers/job/Process-Technician_JR4"]


def test_a_title_written_short_still_matches():
    """The review of Oct 15: a title word counted only when it began with the searched word, so "Equipment Tech II",
    "Field Service Engr" and "Sr. Maint Tech" never matched a technician's or an engineer's search. A title's short way
    of writing a word counts as the word, and a searched short word finds the whole one. The review of 0.3.189: "Tech"
    is a technician's only where a technician's title puts it (at the end, before a level, a shift or a dash), never
    the technology trade's "Tech Lead" or "Tech Program Manager"; "Acct" is an Account's (a sales job), never an
    Accountant's; and a three-letter word still finds the words it begins ("med tech" a Medical Technologist)."""
    from job_apply.search import title_matches

    assert title_matches("Equipment Tech II", "equipment technician")
    assert title_matches("Field Service Engr", "field service engineer")
    assert title_matches("Sr. Maint Tech", "maintenance technician")
    assert title_matches("Pharmacy Tech - Nights", "technician")
    assert title_matches("Laboratory Technician", "lab tech")
    assert title_matches("Engineering Technician", "engineer")
    assert title_matches("Field Service Engineer", "field service engr")
    assert title_matches("Medical Technologist", "med tech")
    assert title_matches("Veterinary Technician", "vet")
    assert title_matches("Biomedical Equipment Technician", "bio")
    for title in ("Tech Lead, Platform", "Tech Program Manager", "Sr. Tech Program Manager", "Tech Analyst",
                  "Ed Tech Coordinator", "Tech Ops Specialist", "Tech Sales Representative", "Recruiter - Tech",
                  "Talent Acquisition Partner - Tech", "Account Executive - Ed Tech", "Tech/Data Recruiter",
                  "Tech, Media & Telecom Analyst", "Hi Tech Sales Manager"):
        assert not title_matches(title, "technician"), title
    for title in ("Adjunct Faculty - ENG", "Faculty, ENG 101"):  # (a college's English course)
        assert not title_matches(title, "engineer | technician"), title
    for title in ("Key Acct Exec", "Acct Exec", "Sr Acct Mgr"):
        assert not title_matches(title, "accountant"), title


# --------------------------------------------------------------------- a page a parser no longer reads
# A parser that no longer reads its site's page finds nothing, which looked like a search that
# found nothing: the nightly's search check couldn't tell a dead parser from one that works.

def one_search(kind, cfg, answer, query="technician", location=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies(query, location=location, client=client,
                                          companies=[{"name": "X Co", "search": {kind: cfg}}])
    return asyncio.run(go())


CHANGED = "<html><body><div class='new-design'><p>Careers</p></div></body></html>"


@pytest.mark.parametrize("kind, cfg, board", [
    ("applicantstack", "asco", "https://asco.applicantstack.com/x/openings"),
    ("phoenixchildrens", "https://careers.pchco.org", "https://careers.pchco.org/Positions/"),
    ("jobvite", "kco", "https://jobs.jobvite.com/kco/jobs")])
def test_a_whole_board_with_no_openings_at_all_is_said(kind, cfg, board):
    """An employer's whole board (not a search's answer) with none on it, on a page without the board's own
    frame: said, so a changed page isn't taken for no openings."""
    out = one_search(kind, cfg, lambda request: httpx.Response(200, text=CHANGED))
    assert out["results"] == []
    assert out["errors"] == {"X Co": f"SearchError: No job list from {board} (neither openings nor the board's own "
                                     "page)"}


@pytest.mark.parametrize("kind, cfg, page", [
    ("applicantstack", "asco",
     '<div id="ascontent"><div id="contenttitle">Job Openings</div><p>No openings.</p></div>'),
    ("phoenixchildrens", "https://careers.pchco.org", '<div class="positions"><div class="blog-items"></div></div>'),
    ("jobvite", "kco", '<article class="jv-page-body"><p>There are no open positions.</p></article>')])
def test_a_whole_board_on_its_own_page_with_none_on_it_has_none(kind, cfg, page):
    """On the board's own page, none is none: SCREEN's lists one opening some weeks (the review of 0.3.190)."""
    out = one_search(kind, cfg, lambda request: httpx.Response(200, text=f"<html><body>{page}</body></html>"))
    assert out == {**out, "results": [], "errors": {}}


VALLEYWISE_NONE = """<div class="jobs-section"><h1>
              0

                zzqxjv jobs

              found
            </h1></div>"""


def test_a_talemetry_search_that_finds_nothing_says_so_and_a_changed_page_is_said():
    out = one_search("talemetry", "https://jobs.vwco.org", lambda request: httpx.Response(200, text=VALLEYWISE_NONE))
    assert out["results"] == [] and out["errors"] == {}
    out = one_search("talemetry", "https://jobs.vwco.org", lambda request: httpx.Response(200, text=CHANGED))
    assert out["errors"] == {"X Co": "SearchError: No job list from https://jobs.vwco.org/jobs/search "
                                     "(neither openings nor how many it found)"}


def test_a_talemetry_site_that_answers_with_a_bot_check_is_said_and_asked_once():
    """Valleywise Health's job site, the runs of Nov 17 to 20: an AWS WAF challenge (202, no page, the header
    x-amzn-waf-action) was reported as a job list that had changed. It's a bot check: said so, never asked again."""
    asked = []

    def challenge(request):
        asked.append(str(request.url))
        return httpx.Response(202, text="", headers={"x-amzn-waf-action": "challenge"})

    out = one_search("talemetry", "https://jobs.vwco.org", challenge)
    assert out["errors"] == {"X Co": "SearchError: https://jobs.vwco.org answered with a bot check; "
                                     "search it on its own page"}
    assert len(asked) == 1, asked


def test_randstads_page_without_its_search_results_is_said():
    empty = (RANDSTAD_PAGE.split('"searchResults"')[0]
             + '"searchResults":{"totalSize":0,"hits":[]}};</script></body></html>')
    cfg = "https://www.randco.com/jobs/internal"
    out = one_search("randstad", cfg, lambda request: httpx.Response(200, text=empty), location="AZ")
    assert out["results"] == [] and out["errors"] == {}
    out = one_search("randstad", cfg, lambda request: httpx.Response(200, text=CHANGED), location="AZ")
    assert out["errors"] == {"X Co": "SearchError: No job list in Randstad's page (its window.__ROUTE_DATA__ has no "
                                     "searchResults)"}


def test_kpmgs_list_counting_openings_it_doesnt_show_readably_is_said():
    out = kpmg_search(lambda request: kpmg_answer(['<div class="tile">Senior Analyst</div>'], size=135), "analyst")
    assert out["errors"] == {"KPMG": "SearchError: No job list from " + search_module.KPMG_API
                                     + " (it counts 135 openings, none of them readable)"}
    out = kpmg_search(lambda request: kpmg_answer([], size=0), "analyst")
    assert out["results"] == [] and out["errors"] == {}


def sf_none(recent_rows, site_name="APS"):
    """A SuccessFactors search that matched nothing, as APS's draws it (live, Oct 2026): a notice
    and, under it, the site's most recent jobs, of any kind."""
    return (f'<html><body><div class="alert alert-block" id="noresults"><div id="attention"><label>There are currently '
            f'no open positions matching "<span class="attention securitySearchString">zzqxjv AND AZ</span>".</label>'
            f'</div><div id="noresults-message"><label>The {len(recent_rows)} most recent jobs posted by {site_name} '
            f'are listed below for your convenience.</label></div></div>'
            + sf_page(recent_rows, 1, len(recent_rows))[len("<html><body>"):])


def test_a_successfactors_search_that_matched_nothing_lists_none_of_the_recent_jobs_it_shows():
    """Its "most recent jobs" aren't matches: listed, they were a search's results ("matched on its
    description") for a search that found nothing."""
    recent = [sf_row("1100", "Customer Service Representative", "Phoenix, AZ, US, 85004"),
              sf_row("1101", "Lineworker Apprentice", "Tempe, AZ, US, 85281"),
              sf_row("1102", "Accountant II", "Phoenix, AZ, US, 85004")]
    asked = []

    def answer(request):
        asked.append(request)
        return httpx.Response(200, text=sf_none(recent))
    out = run_sf(answer, query="relay technician", location="AZ")
    assert out["results"] == [] and out["errors"] == {} and len(asked) == 1


def test_a_successfactors_page_with_neither_openings_nor_none_is_said():
    out = run_sf(lambda request: httpx.Response(200, text=CHANGED), query="technician", location="AZ")
    assert out["errors"] == {"Qorvo": "SearchError: No job list from https://careers.qorvo.com/search/"}


def test_posted_within_days_leaves_out_older_openings_and_keeps_those_with_no_date():
    """The design of Oct 18, F2: search_company_jobs(posted_within_days=) leaves out an opening its site says was
    posted longer ago; one whose site gives no date (seven systems give none), or a date it can't read, stays."""
    from datetime import date, timedelta

    from job_apply.search import Listing, keep_listings

    def ago(days):
        return (date.today() - timedelta(days=days)).isoformat()

    jobs = [{"id": 1, "title": "Field Service Engineer", "location": {"name": "Phoenix, AZ"}, "updated_at": ago(3)},
            {"id": 2, "title": "Field Service Engineer II", "location": {"name": "Phoenix, AZ"}, "updated_at": ago(20)},
            {"id": 3, "title": "Field Service Engineer III", "location": {"name": "Phoenix, AZ"}},
            {"id": 4, "title": "Lead Field Service Engineer", "location": {"name": "Phoenix, AZ"},
             "updated_at": "sometime soon"}]

    async def go(**kw):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"jobs": jobs}))
        async with httpx.AsyncClient(transport=transport) as client:
            return await search_companies("field service", location="AZ", client=client,
                                          companies=[{"name": "GH Co", "search": {"greenhouse": "ghco"}}], **kw)

    assert len(asyncio.run(go())["results"]) == 4
    kept = asyncio.run(go(posted_within_days=7))["results"]
    assert [r["external_id"] for r in kept] == ["1", "3", "4"]
    assert [r["external_id"] for r in asyncio.run(go(posted_within_days=30))["results"]] == ["1", "2", "3", "4"]
    listings = [Listing(company="", title="Technician", url=f"https://x/{n}", location="Phoenix, AZ", posted=posted)
                for n, posted in enumerate(["Posted Today", "Posted 30+ Days Ago", "", "09/29/2000"])]
    assert [r["url"] for r in keep_listings("X Co", listings, ["az"], 10, posted_within_days=14)] == \
        ["https://x/0", "https://x/2"]


# ------------------------------------------------------------------ where the job is done (the design of Oct 18, F3)


def test_the_lists_say_where_their_jobs_are_done_from_their_fields_or_the_location():
    """Paycom's remoteType, iCIMS's "Location Type" detail, an Oracle requisition's WorkplaceTypeCode, SmartRecruiters'
    remote flag and a Workday posting's remoteType (where given), else the location's words ("Remote - US", the
    State of Arizona's "REMOTE OPTIONS"): a result carries workplace and where it came from; one that doesn't say has
    neither."""
    from job_apply.search import Listing, _oracle_listings, keep_listings, parse_icims, parse_paycom

    paycom = parse_paycom(paycom_answer([paycom_job(1, "Tech (1)", "Phoenix, AZ", remote="Remote"),
                                         paycom_job(2, "Tech (2)", "Phoenix, AZ", remote="On-site"),
                                         paycom_job(3, "Tech (3)", "Phoenix, AZ")]), "X")
    assert [(x.workplace, x.workplace_source, x.notes) for x in paycom] == [
        ("remote", "structured", []), ("onsite", "structured", []), ("", "", [])]
    page = _icims_results([("Recruiter", "US-AZ-Phoenix")], 0, 0).replace(
        '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Category</dt>',
        '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Location Type</dt>'
        '<dd class="iCIMS_JobHeaderData"><span>Onsite</span></dd></div>'
        '<div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Category</dt>')
    assert [(r.location, r.workplace) for r in parse_icims(page, "https://careers-x.icims.com")] == [
        ("US-AZ-Phoenix", "onsite")]
    oracle = _oracle_listings({"items": [{"requisitionList": [
        {"Id": "1", "Title": "Tech", "PrimaryLocation": "Phoenix, AZ, US", "WorkplaceTypeCode": "ORA_HYBRID"},
        {"Id": "2", "Title": "Tech", "PrimaryLocation": "Phoenix, AZ, US"}]}]}, "x.oraclecloud.com", "CX_1")
    assert [x.workplace for x in oracle] == ["hybrid", ""]
    listings = [Listing(company="", title="Technician", url=f"https://x/{n}", location=place)
                for n, place in enumerate(["Remote - US", "Remote (Arizona)", "Phoenix, AZ", "Phoenix, AZ (Hybrid)"])]
    listings.append(Listing(company="", title="Technician", url="https://x/4", location="Remote - US",
                            workplace="hybrid", workplace_source="structured"))  # (its field says better)
    rows = keep_listings("X Co", listings, [], 10)
    assert [(r.get("workplace"), r.get("workplace_source")) for r in rows] == [
        ("remote", "location"), ("remote", "location"), (None, None), ("hybrid", "location"), ("hybrid", "structured")]


def test_a_successfactors_postings_on_site_line_says_where_its_done():
    from job_apply.search import Listing, rmk_search

    async def read(url):
        return edwards_posting("Field Service Engineer", "Service", "", "Phoenix AZ", "United States", "On-Site")

    async def capture(url, url_part, timeout=25000, want=None, rewrite=None):
        rewrite(json.loads(json.dumps(RMK_PAGE_BODY)))
        return {"totalJobs": 1,
                "jobSearchResult": [rmk_job("171942", "Field Service Engineer", "Field-Service-Engineer")]}

    found: list[Listing] = []
    asyncio.run(rmk_search(capture, {"url": "https://jobs.example.com/search/?q="}, "field service", found, read=read))
    assert [(x.location, x.workplace, x.workplace_source) for x in found] == [("Phoenix, AZ", "onsite", "structured")]


def test_workplace_leaves_out_only_openings_that_surely_say_another(srv, monkeypatch):
    """search_company_jobs(workplace=): an opening its list (its field or its location's words), or its job in the
    tracker, says is done another way is left out (`other_workplace` counts them); one that doesn't say, or whose
    posting only says it in its sentences, stays. A workplace that isn't one is refused in plain words."""
    import job_apply.server as server
    from mcp.server.mcpserver.exceptions import ToolError

    async def fake(query, names, location, limit, **kw):
        return {"results": [
            {"company": "Lever Co", "title": "Remote FSE", "url": "https://jobs.lever.co/leverco/remote",
             "workplace": "remote", "workplace_source": "location"},
            {"company": "Lever Co", "title": "Onsite FSE", "url": "https://jobs.lever.co/leverco/onsite",
             "workplace": "onsite", "workplace_source": "structured"},
            {"company": "Lever Co", "title": "Maybe FSE", "url": "https://jobs.lever.co/leverco/maybe",
             "workplace": "onsite", "workplace_source": "text"},
            {"company": "Lever Co", "title": "Unsaid FSE", "url": "https://jobs.lever.co/leverco/unsaid"},
            {"company": "Lever Co", "title": "Tracked FSE", "url": "https://jobs.lever.co/leverco/tracked"}],
            "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    srv.tracker().upsert({"url": "https://jobs.lever.co/leverco/tracked", "title": "Tracked FSE", "company": "Lever Co",
                          "workplace": "onsite", "workplace_source": "structured"})
    out = asyncio.run(server.search_company_jobs("field service", workplace="remote, hybrid"))
    assert [r["title"] for r in out["results"]] == ["Remote FSE", "Maybe FSE", "Unsaid FSE"]
    assert out["other_workplace"] == 2
    out = asyncio.run(server.search_company_jobs("field service", workplace="on-site"))
    assert [r["title"] for r in out["results"]] == ["Onsite FSE", "Maybe FSE", "Unsaid FSE", "Tracked FSE"]
    assert out["results"][3]["workplace"] == "onsite"  # (said by its job in the tracker)
    full = asyncio.run(server.search_company_jobs("field service"))
    assert len(full["results"]) == 5 and "other_workplace" not in full
    with pytest.raises(ToolError, match="workplace is remote, hybrid or onsite"):
        asyncio.run(server.search_company_jobs("field service", workplace="anywhere"))


def test_within_miles_leaves_out_only_openings_surely_farther_from_home(srv, job_apply_home, monkeypatch):
    """The design of Oct 18, F8: search_company_jobs(within_miles=) leaves out an opening every place of which is a
    town the plugin knows and the nearest farther from the profile's home town (made up: Chandler, AZ) than asked
    (`farther_away` counts them); one whose place it doesn't know, that names more than it places, or that is remote
    stays, and a hybrid one is judged by its place. Results whose place it knows carry `miles` and `miles_to`. A
    distance that isn't one, or a profile without a home town it knows, is refused in plain words."""
    import job_apply.server as server
    from mcp.server.mcpserver.exceptions import ToolError

    def row(title, location, **said):
        return {"company": "Lever Co", "title": title, "location": location,
                "url": f"https://jobs.lever.co/leverco/{title.split()[0].lower()}", **said}

    async def fake(query, names, location, limit, **kw):
        return {"results": [row("Mesa FSE", "Mesa, AZ"), row("Tucson FSE", "Tucson, AZ"),
                            row("Remote FSE", "Las Vegas, NV", workplace="remote", workplace_source="structured"),
                            row("Hybrid FSE", "Tucson, AZ (Hybrid)", workplace="hybrid", workplace_source="location"),
                            row("Unsaid FSE", "2 Locations"), row("More FSE", "Tucson, AZ (+2 more)"),
                            row("Austin FSE", "Nowhereton, TX")],
                "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    out = asyncio.run(server.search_company_jobs("field service", within_miles=25))
    assert [r["title"] for r in out["results"]] == ["Mesa FSE", "Remote FSE", "Unsaid FSE", "More FSE", "Austin FSE"]
    assert out["farther_away"] == 2
    assert (out["results"][0]["miles"], out["results"][0]["miles_to"]) == (8, "Mesa, AZ")
    assert "miles" not in out["results"][2] and "miles" not in out["results"][4]
    # (the review, L5) whether the distance is to the job's only place, or only to the nearest it names
    assert out["results"][0]["miles_sure"] is True and out["results"][3]["miles_sure"] is False
    out = asyncio.run(server.search_company_jobs("field service", within_miles=100))
    assert out["farther_away"] == 0 and len(out["results"]) == 7
    full = asyncio.run(server.search_company_jobs("field service"))
    assert "farther_away" not in full and "miles" not in full["results"][0]
    for bad in (0, -5, float("nan")):
        with pytest.raises(ToolError, match="within_miles is a distance in miles"):
            asyncio.run(server.search_company_jobs("field service", within_miles=bad))
    profile = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
    del profile["personal"]["address"]["city"]
    (job_apply_home / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    with pytest.raises(ToolError, match="your profile doesn't say it: add your city and state in your profile"):
        asyncio.run(server.search_company_jobs("field service", within_miles=25))
    assert len(asyncio.run(server.search_company_jobs("field service"))["results"]) == 7  # (nothing breaks)


# ------------------------------------------------------------------ employment type (the design of Oct 18, F6)


def test_the_lists_keep_the_employment_type_their_fields_give():
    """Paycom's positionType, Phoenix Children's schedule ("department | schedule | place"), SmartRecruiters'
    typeOfEmployment and ASML's job_type, as each words it (employment.types_of reads them); none when none is given."""
    from job_apply import employment
    from job_apply.search import parse_paycom, parse_phoenixchildrens, parse_sitecore

    paycom = parse_paycom(paycom_answer([paycom_job(1, "Tech (1)", "Phoenix, AZ")]), "X")
    assert paycom[0].employment_type == "Full Time" and paycom[0].to_dict()["employment_type"] == "Full Time"
    pch = {x.title: x for x in parse_phoenixchildrens(PCH_PAGE, "https://careers.pchco.org")}
    assert pch["Recruiter"].employment_type == "Full-Time"
    assert employment.types_of(pch["Recruiter"].employment_type) == ["full_time"]
    asml = parse_sitecore(ASML_ANSWER)
    assert asml[0].employment_type == "Fix" and employment.types_of("Fix") == []  # (names none: never filtered by)
    bare = parse_paycom(paycom_answer([{**paycom_job(2, "Tech (2)", "Phoenix, AZ"), "positionType": ""}]), "X")
    assert "employment_type" not in bare[0].to_dict()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"totalFound": 2, "content": [
            {"id": "1", "name": "Technician", "location": {"city": "Chandler", "region": "AZ", "country": "us"},
             "typeOfEmployment": {"label": "Part-time"}},
            {"id": "2", "name": "Technician II", "location": {"city": "Chandler", "region": "AZ", "country": "us"}}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_module._smartrecruiters(client, "EXAMPLE1", "technician", 10, [])

    assert [x.employment_type for x in asyncio.run(go())] == ["Part-time", ""]


def test_employment_type_leaves_out_only_openings_that_say_theyre_of_other_types(srv, monkeypatch):
    """search_company_jobs(employment_type=): an opening its list (or its job in the tracker) says is only of other
    types is left out (`other_employment_type` counts them); one that doesn't say, or whose words name no type, stays.
    A type that isn't one is refused in plain words. add_job keeps Indeed's job_type."""
    import job_apply.server as server
    from mcp.server.mcpserver.exceptions import ToolError

    async def fake(query, names, location, limit, **kw):
        return {"results": [
            {"company": "Lever Co", "title": "Full FSE", "url": "https://jobs.lever.co/leverco/full",
             "employment_type": "Full Time"},
            {"company": "Lever Co", "title": "Part FSE", "url": "https://jobs.lever.co/leverco/part",
             "employment_type": "Part Time"},
            {"company": "Lever Co", "title": "Both FSE", "url": "https://jobs.lever.co/leverco/both",
             "employment_type": "Full or Part Time"},
            {"company": "Lever Co", "title": "Regular FSE", "url": "https://jobs.lever.co/leverco/regular",
             "employment_type": "Regular"},
            {"company": "Lever Co", "title": "Unsaid FSE", "url": "https://jobs.lever.co/leverco/unsaid"},
            {"company": "Lever Co", "title": "Tracked FSE", "url": "https://jobs.lever.co/leverco/tracked"}],
            "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    job = srv.add_job(url="https://jobs.lever.co/leverco/tracked", title="Tracked FSE", company="Lever Co",
                      employment_type="Contract", source="indeed")["job"]
    assert srv.tracker().get(job["id"])["employment_type"] == "Contract"
    out = asyncio.run(server.search_company_jobs("field service", employment_type="full_time"))
    # (the second review) a contract job's field says nothing of its schedule: it stays for Full-time
    assert [r["title"] for r in out["results"]] == ["Full FSE", "Both FSE", "Regular FSE", "Unsaid FSE", "Tracked FSE"]
    assert out["other_employment_type"] == 1 and out["results"][0]["employment_types"] == ["full_time"]
    out = asyncio.run(server.search_company_jobs("field service", employment_type="internship"))
    assert [r["title"] for r in out["results"]] == ["Full FSE", "Part FSE", "Both FSE", "Regular FSE", "Unsaid FSE"]
    out = asyncio.run(server.search_company_jobs("field service", employment_type="part-time, contract"))
    assert [r["title"] for r in out["results"]] == ["Part FSE", "Both FSE", "Regular FSE", "Unsaid FSE", "Tracked FSE"]
    assert out["results"][4]["employment_types"] == ["contract"]  # (its job in the tracker says it)
    full = asyncio.run(server.search_company_jobs("field service"))
    assert len(full["results"]) == 6 and "other_employment_type" not in full
    with pytest.raises(ToolError, match="employment_type is full_time, part_time, contract"):
        asyncio.run(server.search_company_jobs("field service", employment_type="forever"))


def test_exclude_leaves_out_a_title_that_has_one_of_its_words_whole(srv, monkeypatch):
    """The design of Oct 18, F4: search_company_jobs(exclude=) leaves out an opening whose title has one of the words
    or titles as whole words, any case (`excluded_titles` counts them): "Senior" never leaves out a Seniority Clerk.
    Without it, nothing is left out, the profile's own avoid_titles neither (the desk shows those under All)."""
    import job_apply.server as server

    async def fake(query, names, location, limit, **kw):
        return {"results": [
            {"company": "Lever Co", "title": title, "url": f"https://jobs.lever.co/leverco/{i}"}
            for i, title in enumerate(["Senior FSE", "FSE", "Seniority Clerk", "Call Center Agent", "FSE (LEAD)",
                                       "Team Leader"])], "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    out = asyncio.run(server.search_company_jobs("field service", exclude=["senior", "Call  Center", "Lead", " "]))
    assert [r["title"] for r in out["results"]] == ["FSE", "Seniority Clerk", "Team Leader"]
    assert out["excluded_titles"] == 3 and out["count"] == 3
    full = asyncio.run(server.search_company_jobs("field service", exclude=[]))
    assert len(full["results"]) == 6 and "excluded_titles" not in full


# ----------------------------------------------------------------- Paylocity (AGS) and Google's careers site

FIXTURES = Path(__file__).parent / "fixtures" / "search"
PAYLOCITY_PAGE = (FIXTURES / "paylocity_ags.html").read_text(encoding="utf-8")
PAYLOCITY_BOARD = "https://recruiting.paylocity.com/recruiting/jobs/All/22740a18-014a-4a4a-9639-34a52f9679c4/AGS"
GOOGLE_PAGE = (FIXTURES / "google_careers_henderson.html").read_text(encoding="utf-8")
GOOGLE_CFG = {"location": "Henderson, NV, USA"}


def test_a_paylocity_board_is_read_from_its_pages_data():
    """AGS's Paylocity board holds all its openings in one page's data (window.pageData, Nov 2026): the posting's
    page, a place from its city or its metro, and the date. The state's filter keeps the Las Vegas area's."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=PAYLOCITY_PAGE)
    out = one_search("paylocity", PAYLOCITY_BOARD, answer, query="", location="Las Vegas, NV")
    assert asked == [PAYLOCITY_BOARD] and out["errors"] == {}
    rows = {r["title"]: r for r in out["results"]}
    # (the Duluth, Georgia opening is left out; the field technician working from home in Las Vegas has no city, so the
    # metro names it; the remote one names no place and stays, said to be one to check)
    assert set(rows) == {"VP of Data & Analytics", "Field Service Technician - Las Vegas, NV",
                         "Logistics Supervisor", "Technical Operations Specialist"}
    vp = rows["VP of Data & Analytics"]
    assert (vp["location"], vp["posted"], vp["external_id"], vp["url"]) == (
        "Las Vegas, NV", "2026-11-06", "4648558", "https://recruiting.paylocity.com/Recruiting/Jobs/Details/4648558")
    assert rows["Field Service Technician - Las Vegas, NV"]["location"] == "Las Vegas, NV"
    assert rows["Logistics Supervisor"]["location"] == "North Las Vegas, NV"
    remote = rows["Technical Operations Specialist"]
    assert (remote["location"], remote["workplace"], remote["workplace_source"]) == ("Remote", "remote", "structured")
    assert not any(r["ats"] != "custom" for r in out["results"])  # (the desk doesn't drive Paylocity)
    out = one_search("paylocity", PAYLOCITY_BOARD, answer, query="logistics")  # (titles are matched here)
    assert [r["title"] for r in out["results"]] == ["Logistics Supervisor"]


def test_a_paylocity_opening_with_no_place_is_kept_to_check():
    page = PAYLOCITY_PAGE.replace('"IsRemote": true', '"IsRemote": false')
    page = re.sub(r'"JobLocation": \{[^}]*"Duluth"[^}]*\}', '"JobLocation": null', page, count=1)
    out = one_search("paylocity", PAYLOCITY_BOARD, lambda request: httpx.Response(200, text=page), query="",
                     location="Las Vegas, NV")
    nowhere = [r for r in out["results"] if r["location"] == ""]
    assert [r["title"] for r in nowhere] == ["Technical Operations Specialist", "Technical Project Manager"]
    assert all(r["notes"] == ["no location given; check the posting"] for r in nowhere)


def test_a_paylocity_board_that_is_empty_or_not_read_or_refused_is_said():
    cfg = PAYLOCITY_BOARD
    page = 'window.pageData = {"Jobs": [], "ModuleTitle": "AGS"};'
    out = one_search("paylocity", cfg, lambda request: httpx.Response(200, text=page))
    assert out["results"] == [] and out["errors"] == {}  # (none is none)
    said = {"X Co": "SearchError: No job list in the Paylocity board's page (its window.pageData has no Jobs)"}
    for bad in (CHANGED, 'window.pageData = {"Jobs": null};', 'window.pageData = {"Jobs": ', 'window.pageData = [];'):
        assert one_search("paylocity", cfg, lambda request, text=bad: httpx.Response(200, text=text))["errors"] == said
    out = one_search("paylocity", cfg, lambda request: httpx.Response(403, text="Access denied"))
    assert out["errors"] == {"X Co": f"SearchError: HTTP 403 from {cfg}"}
    out = one_search("paylocity", "https://example.com/jobs", lambda request: httpx.Response(200, text=PAYLOCITY_PAGE))
    assert "isn't a recruiting.paylocity.com board address" in out["errors"]["X Co"]


def test_googles_careers_page_is_read_for_the_one_place_it_was_asked_for():
    """Google's results page for Henderson carries its openings as data (AF_initDataCallback 'ds:1', Nov 2026), each
    listing the places it is open in; those that name Henderson stay, and only the one page is asked for."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, text=GOOGLE_PAGE)
    out = one_search("google_careers", GOOGLE_CFG, answer, query="", location="Henderson, NV")
    assert asked == ["https://www.google.com/about/careers/applications/jobs/results/"
                     "?location=Henderson%2C+NV%2C+USA"] and out["errors"] == {}
    # (the Ohio one, the state-wide Nevada ones and Utah's aren't Henderson; "Nevada, USA" is no city)
    assert [(r["title"], r["location"], r["external_id"], r["posted"], r["url"]) for r in out["results"]] == [
        ("Data Center Operations Manager", "Henderson, NV", "111617309763609286", "2026-10-30",
         "https://www.google.com/about/careers/applications/jobs/results/111617309763609286-data-center-operations-manager"),
        ("Data Center Technician III, Cloud Services", "Henderson, NV", "140848925899662022", "2026-10-30",
         "https://www.google.com/about/careers/applications/jobs/results/140848925899662022-"
         "data-center-technician-iii-cloud-services")]
    assert all(r["ats"] == "custom" and not r["notes"] for r in out["results"])
    out = one_search("google_careers", GOOGLE_CFG, answer, query="manager")
    assert [r["title"] for r in out["results"]] == ["Data Center Operations Manager"]
    assert len(asked) == 2  # (one request a search, whatever its wordings)


def test_googles_place_is_the_block_s_and_a_longer_list_than_its_page_is_said_on_each_opening():
    page = GOOGLE_PAGE.replace("}, sideChannel", "}, sideChannel").replace('], null, 5, 20]', '], null, 31, 20]')
    assert page != GOOGLE_PAGE
    out = one_search("google_careers", GOOGLE_CFG, lambda request: httpx.Response(200, text=page), query="")
    assert [r["notes"] for r in out["results"]] == [["Google lists 31 openings for the place; only the first page's 5 "
                                                     "are read"]] * 2
    out = one_search("google_careers", {"location": "Mesa, AZ, USA"},  # (another place of the same page's openings)
                     lambda request: httpx.Response(200, text=GOOGLE_PAGE), query="")
    assert {r["title"]: r["location"] for r in out["results"]} == {
        "Data Center Technician III, Cloud Services": "Mesa, AZ", "Data Center Operations Manager": "Mesa, AZ"}


def test_googles_page_that_is_empty_or_not_read_or_refused_is_said():
    cfg = GOOGLE_CFG
    none = "AF_initDataCallback({key: 'ds:1', hash: '2', data:[null, null, 0, 20], sideChannel: {}});"
    out = one_search("google_careers", cfg, lambda request: httpx.Response(200, text=none))
    assert out["results"] == [] and out["errors"] == {}  # (a place with no openings)
    said = "SearchError: No job list in Google's careers page (its data 'ds:1' isn't a list of openings)"
    for bad in (CHANGED, "AF_initDataCallback({key: 'ds:0', hash: '2', data:[[]], sideChannel: {}});",
                "AF_initDataCallback({key: 'ds:1', hash: '2', data:{}, sideChannel: {}});",
                "AF_initDataCallback({key: 'ds:1', hash: '2', data:[null, null, 7, 20], sideChannel: {}});",
                "AF_initDataCallback({key: 'ds:1', hash: '2', data:[[", "AF_initDataCallback({key: 'ds:1', data:"):
        out = one_search("google_careers", cfg, lambda request, text=bad: httpx.Response(200, text=text))
        assert out["results"] == [] and out["errors"] == {"X Co": said}, bad
    shaped = "SearchError: No job list in Google's careers page (an opening in it isn't shaped as expected)"
    for bad in ('[["1", "Data Center Technician"]]', '["not a job"]', '[["1", "T", 3, 4, 5, 6, 7, 8, "Google", "x"]]'):
        page = f"AF_initDataCallback({{key: 'ds:1', hash: '2', data:[{bad}, null, 1, 20], sideChannel: {{}}}});"
        out = one_search("google_careers", cfg, lambda request, text=page: httpx.Response(200, text=text))
        assert out["errors"] == {"X Co": shaped}, bad
    page = ("AF_initDataCallback({key: 'ds:1', hash: '2', "
            "data:[[[null, \"T\", 3, 4, 5, 6, 7, 8, 9, []]], null, 1, 20], sideChannel: {}});")
    out = one_search("google_careers", cfg, lambda request: httpx.Response(200, text=page))
    assert out["errors"] == {"X Co": "SearchError: No job list in Google's careers page (an opening in it has no id "
                                     "or title)"}
    out = one_search("google_careers", cfg, lambda request: httpx.Response(403, text="Forbidden"))
    assert out["errors"] == {"X Co": "SearchError: HTTP 403 from " + search_module.GOOGLE_RESULTS}
    out = one_search("google_careers", {}, lambda request: httpx.Response(200, text=GOOGLE_PAGE))
    assert "KeyError" in out["errors"]["X Co"]


def test_googles_bot_check_ends_its_search_and_is_never_asked_again():
    """Google's /sorry/ page (a redirect that answers 429) is a bot check: said, never retried or worked around."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.path.startswith("/sorry/"):
            return httpx.Response(429, text="unusual traffic")
        return httpx.Response(302, headers={"Location": "https://www.google.com/sorry/index?continue=x"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await search_companies("technician", client=client, companies=[
                {"name": "X Co", "search": {"google_careers": GOOGLE_CFG}}])
    out = asyncio.run(go())
    assert out["results"] == [] and out["errors"] == {
        "X Co": "SearchError: www.google.com answered with a bot check; search it on its own page"}
    assert len(asked) == 2  # (the page, and where it sent the request: no retry)


def test_the_las_vegas_list_searches_ags_and_googles_henderson_site_through_their_readers():
    import yaml as _yaml

    from job_apply.search import employer_lists

    entries = {c["name"]: c for c in _yaml.safe_load(
        employer_lists()["las-vegas"].read_text(encoding="utf-8"))["companies"]}
    ags, google = entries["AGS (PlayAGS)"], entries["Google (Henderson data center)"]
    assert ags["search"] == {"paylocity": PAYLOCITY_BOARD} and "no_search" not in ags
    assert ags["careers_url"] == PAYLOCITY_BOARD and ags["ats"] == "custom"
    assert google["search"] == {"google_careers": GOOGLE_CFG} and "no_search" not in google
    assert {"paylocity", "google_careers"} <= set(search_module.CLIENT_SIDE)
    assert search_module.wordings_for("google_careers", "data center technician") == ["data center technician"]


def test_the_las_vegas_employers_left_without_a_search_say_what_was_found():
    """Nov 11, 2026: Zappos' amazon.jobs search can be narrowed to it but had none near Las Vegas; PlayStudios'
    Dayforce board answered its search call with 403; Insight Global's board reads a sign-in-protected service."""
    from job_apply.search import employer_lists

    entries = {c["name"]: c for c in yaml.safe_load(
        employer_lists()["las-vegas"].read_text(encoding="utf-8"))["companies"]}
    said = {name: " ".join(entries[name]["no_search"].split()) for name in
            ("Zappos", "PlayStudios", "Insight Global (contract jobs)")}
    assert all("search" not in entries[name] for name in said)
    assert "can be narrowed to Zappos" in said["Zappos"] and "no openings near Las Vegas" in said["Zappos"]
    assert "Dayforce" in said["PlayStudios"] and "403" in said["PlayStudios"]
    assert "sign-in" in said["Insight Global (contract jobs)"]
    assert "can't be narrowed" not in said["Zappos"] and "isn't a system" not in said["PlayStudios"]


# ------------------------------------------------- an hourly employer: once, by place, paced (the hourly lists)

SIX = ("Alpha Wrangler | Beta Wrangler | Gamma Wrangler | Delta Wrangler | Epsilon Wrangler | Zeta Wrangler"
       " | Server")
HOURLY_WD = {"name": "Hourly Co", "hourly": True,
             "search": {"workday": "https://hourlyco.wd1.myworkdayjobs.com/External"}}
ORDINARY_WD = {"name": "Plain Co", "search": {"workday": "https://plainco.wd1.myworkdayjobs.com/External"}}


def hourly_workday_answer(asked: list[dict], titles: list[str], where: str = "Chandler, AZ"):
    """A Workday site with one page of openings in Chandler (no "N Locations": no place pages)."""
    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body)
        out = {"jobPostings": [{"title": t, "externalPath": f"/job/X/R{i}", "locationsText": where,
                                "bulletFields": [f"R{i}"]} for i, t in enumerate(titles)],
               "total": len(titles)}
        if body["offset"] == 0 and not body["appliedFacets"]:
            out["facets"] = STATE_FACETS
        return httpx.Response(200, json=out)
    return answer


def run_companies(answer, companies, query, location="AZ", limit=20, strict=()):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies(query, location=location, client=client, companies=companies, limit=limit,
                                          strict_titles=strict)
    return asyncio.run(go())


def test_an_hourly_workday_employer_is_asked_once_by_place_and_kept_by_all_the_titles():
    asked: list[dict] = []
    titles = ["Epsilon Wrangler II", "Zeta Wrangler - Nights", "Alpha Wrangler", "Unrelated Clerk",
              "Windows Server Administrator", "Server - Restaurant", "Server Technician"]
    out = run_companies(hourly_workday_answer(asked, titles), [HOURLY_WD], SIX, strict={"server"})
    # one request series, no title, the place filter applied (the unfiltered first page reads the facets)
    assert [(b["searchText"], b["appliedFacets"]) for b in asked] == [("", {}), ("", {"locations": ["loc-chandler"]})]
    assert not out["errors"]
    # the 5th and 6th titles keep theirs; none of the titles, and a kind's title ("Server") read loosely, are dropped
    assert sorted(r["title"] for r in out["results"]) == [
        "Alpha Wrangler", "Epsilon Wrangler II", "Server - Restaurant", "Zeta Wrangler - Nights"]


def test_an_hourly_employer_keeps_forty_openings_in_the_desks_search_and_any_other_employer_the_limit_asked():
    """Dec 14, 2026, near Phoenix: a grocery chain had 41 openings of the starter titles and the desk kept ten of
    them. In the desk's search (hourly_kept) an hourly employer's are kept up to HOURLY_KEEP, nearest first as ever;
    another employer's by the limit; outside it, the limit asked for (limit_per_company says what it says)."""
    titles = [f"Cashier {i}" for i in range(45)]
    ordinary = {**ORDINARY_WD, "name": "Plain Co 2"}
    plain = run_companies(hourly_workday_answer([], titles), [HOURLY_WD], "Cashier", limit=10)
    assert len(plain["results"]) == 10
    with search_module.hourly_kept():
        out = run_companies(hourly_workday_answer([], titles), [HOURLY_WD, ordinary], "Cashier", limit=10)
        big = run_companies(hourly_workday_answer([], titles), [HOURLY_WD], "Cashier", limit=45)
    kept = {name: [r for r in out["results"] if r["company"] == name] for name in ("Hourly Co", "Plain Co 2")}
    assert len(kept["Hourly Co"]) == search_module.HOURLY_KEEP == 40
    assert len(kept["Plain Co 2"]) == 10
    assert len(big["results"]) == 45  # (a larger limit asked for still holds)


def test_an_openings_title_counts_for_the_ordinary_employer_whichever_of_the_titles_it_is():
    """Dec 14, 2026: Starbucks' and AutoZone's openings that were the person's 5th and 8th titles came back marked
    as no title match, so the few an employer keeps were the first four titles' alone. Only the searches sent are
    limited to MAX_ALTERNATIVES: no further request, and the 5th title's opening is kept first."""
    asked: list[dict] = []
    answer = hourly_workday_answer(asked, ["Unrelated Clerk", "Other Clerk", "Zeta Wrangler"])
    out = run_companies(answer, [ORDINARY_WD], SIX, limit=1)
    assert [r["title"] for r in out["results"]] == ["Zeta Wrangler"] and out["results"][0]["title_match"] is True
    assert len(asked) == 2  # (the filter counts few: read once with no title, matched here)
    kept = search_module.keep_listings("Plain Co", [search_module.Listing("Plain Co", "Zeta Wrangler", "https://x/1")],
                                       [], 5, SIX)
    assert kept[0]["title_match"] is True


def test_a_kinds_title_is_read_strictly_among_the_openings_kept_wherever_the_employer_is_searched():
    """The review of Dec 14: an employer searched by title (not by place) read a kind's title loosely, so "Server"
    put a "Windows Server Administrator" first among the few kept."""
    asked: list[dict] = []
    answer = hourly_workday_answer(asked, ["Windows Server Administrator", "Server - Restaurant"])
    out = run_companies(answer, [ORDINARY_WD], SIX + " | Server", limit=1, strict={"server"})
    assert [(r["title"], r["title_match"]) for r in out["results"]] == [("Server - Restaurant", True)]


def test_an_ordinary_workday_employer_with_many_openings_is_asked_for_each_of_the_first_four_titles():
    """Past WORKDAY_WHOLE openings in the place, a site is asked by title, with the one place filter it named."""
    asked: list[dict] = []
    inner = hourly_workday_answer(asked, ["Alpha Wrangler", "Zeta Wrangler"])

    def answer(request: httpx.Request) -> httpx.Response:
        got = inner(request).json()
        if "total" in got:
            got["total"] = 1000
        return httpx.Response(200, json=got)
    with patch.object(search_module, "WORKDAY_PAGE", 1000):
        out = run_companies(answer, [ORDINARY_WD], SIX)
    az = {"locations": ["loc-chandler"]}
    assert [(b["searchText"], b["appliedFacets"]) for b in asked] == [
        ("", {}), ("", az), *((alt, az) for alt in ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler",
                                                    "Delta Wrangler"])]
    assert len(out["results"]) == 2  # (nothing is filtered here; only four are asked for)


def test_an_hourly_employer_with_no_place_given_is_searched_as_any_other():
    asked: list[dict] = []
    run_companies(hourly_workday_answer(asked, ["Alpha Wrangler"]), [HOURLY_WD], SIX, location=None)
    assert [b["searchText"] for b in asked] == ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler", "Delta Wrangler"]


def test_an_hourly_employer_on_a_system_not_asked_by_place_is_searched_as_any_other():
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, json={"jobs": []})
    run_companies(answer, [{"name": "GH Hourly", "hourly": True, "search": {"greenhouse": "ghhourly"}}], SIX)
    assert asked == ["https://boards-api.greenhouse.io/v1/boards/ghhourly/jobs"]


def test_an_hourly_phenom_employer_is_read_by_state_with_no_keywords_over_more_pages(monkeypatch):
    monkeypatch.setattr(search_module, "PHENOM_PAGE", 2)
    asked: list[dict] = []
    names = [f"{w} Wrangler" for w in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta")] + ["Unrelated Clerk"] * 6

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body)
        jobs = [{"jobId": f"J{i}", "reqId": f"J{i}", "title": names[i], "location": "Tempe, Arizona, United States"}
                for i in range(body["from"], min(body["from"] + 2, len(names)))]
        return httpx.Response(200, json={"refineSearch": {"status": 200, "totalHits": len(names),
                                                          "data": {"jobs": jobs}}})
    company = {"name": "Hourly Phenom", "hourly": True, "search": {"phenom": {"host": "careers.example.com"}}}
    out = run_companies(answer, [company], SIX)
    assert len(asked) == 6  # (twelve openings, two a page: more than the four pages an ordinary search reads)
    assert {(a["keywords"], str(a["selected_fields"])) for a in asked} == {("", "{'state': ['Arizona']}")}
    assert sorted(r["title"] for r in out["results"]) == [f"{w} Wrangler" for w in (
        "Alpha", "Beta", "Delta", "Epsilon", "Gamma", "Zeta")]
    asked.clear()  # an ordinary one reads four pages of a long list at most, as before
    run_companies(answer, [{**company, "hourly": False}], "Alpha Wrangler")
    assert len(asked) == 4 and {a["keywords"] for a in asked} == {"Alpha Wrangler"}


def test_a_kind_title_is_matched_strictly_and_a_title_of_the_person_as_title_matches():
    from job_apply.search import title_in_query

    kinds = {"server", "cashier", "stocker"}  # (the titles the desk added for the kinds the person chose)
    assert title_in_query("Server - Restaurant", "Cashier | Server", kinds)
    assert not title_in_query("Windows Server Administrator", "Cashier | Server", kinds)
    assert title_in_query("Windows Server Administrator", "Cashier | Windows Server", kinds)  # (not a kind's title)
    assert not title_in_query("Anything", "", kinds)
    # a title the person wrote themselves is read as scoring reads it (target_hit), a kind's own word or not
    assert title_in_query("Cashier Supervisor", "Cashier | Server") and title_in_query("Server Technician", "Server")
    assert not title_in_query("Cashier Supervisor", "Cashier | Server", kinds)
    # a kind's other spelling counts for the kind's title alone ("Stock Associate" is scored as no title of theirs)
    assert title_in_query("Stock Associate", "Stocker", kinds) and not title_in_query("Stock Associate", "Stocker")


@pytest.fixture
def clock(monkeypatch):
    """A clock the searches' sleeps move, and not slept: [now, the sleeps]."""
    state = SimpleNamespace(now=0.0, sleeps=[])
    real = asyncio.sleep
    waiting: list[float] = []

    async def sleep(seconds, *a, **kw):
        # (a virtual clock: time moves to the earliest wake-up once every task has had its turn to ask to sleep)
        state.sleeps.append(seconds)
        target = state.now + seconds
        waiting.append(target)
        try:
            for _ in range(20):
                await real(0)
            while state.now < target:
                if target == min(waiting):
                    state.now = target
                else:
                    await real(0)
        finally:  # (a sleeper stopped while it waits must not hold the clock for the others)
            waiting.remove(target)
    monkeypatch.setattr(search_module.asyncio, "sleep", sleep)
    monkeypatch.setattr(search_module, "_now", lambda: state.now)
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    return state


def posting_pages(starts: list[tuple[str, float]], clock, count: int):
    """A Workday site whose openings are all "N Locations", so each place is read by its own call."""
    def answer(request: httpx.Request) -> httpx.Response:
        starts.append((request.url.host, clock.now))
        if request.method == "GET":
            return httpx.Response(200, json={"jobPostingInfo": {"location": "Chandler, AZ"}})
        body = json.loads(request.content)
        out = {"jobPostings": [{"title": f"Alpha Wrangler {i}", "externalPath": f"/job/X/R{i}",
                                "locationsText": "2 Locations"} for i in range(count)], "total": count}
        if not body["appliedFacets"] and body["offset"] == 0:
            out["facets"] = WD_FACETS
        return httpx.Response(200, json=out)
    return answer


def test_an_hourly_employers_requests_to_one_site_start_two_seconds_apart_even_place_reads(clock):
    starts: list[tuple[str, float]] = []
    out = run_companies(posting_pages(starts, clock, 6), [HOURLY_WD], SIX)
    assert len(starts) == 2 + 6 and len(out["results"]) == 6  # (both searches, then each place by its own call)
    times = [t for _, t in starts]
    assert all(b - a >= search_module.SITE_PAUSE for a, b in zip(times, times[1:])), times


def test_two_sites_dont_delay_each_other_and_an_ordinary_employer_is_never_delayed(clock):
    starts: list[tuple[str, float]] = []
    other = {**HOURLY_WD, "name": "Other Hourly", "search": {"workday": "https://otherco.wd1.myworkdayjobs.com/E"}}
    run_companies(posting_pages(starts, clock, 2), [HOURLY_WD, other], SIX)
    for host in ("hourlyco.wd1.myworkdayjobs.com", "otherco.wd1.myworkdayjobs.com"):
        times = [t for h, t in starts if h == host]
        assert len(times) == 4
        assert all(b - a >= search_module.SITE_PAUSE for a, b in zip(times, times[1:]))
    # (the clock is shared: each site waited only for its own last request, never for the other's)
    assert clock.now <= 4 * search_module.SITE_PAUSE and len(clock.sleeps) <= 6  # (as long as one site alone takes)
    starts.clear()
    clock.sleeps.clear()
    run_companies(posting_pages(starts, clock, 3), [ORDINARY_WD], "Alpha Wrangler")
    assert len(starts) == 5 and len({t for _, t in starts}) == 1 and clock.sleeps == []  # (all at once, no sleep)


@pytest.mark.parametrize("status", [403, 429])
def test_a_site_that_says_no_to_a_paced_employer_ends_its_search_as_it_does_for_any_other(clock, status):
    def run(company, query):
        asked: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request.method)
            return httpx.Response(status)
        out = run_companies(answer, [company], query)
        return asked, out["errors"]
    hourly = run(HOURLY_WD, "Alpha Wrangler | Beta Wrangler")
    ordinary = run(ORDINARY_WD, "Alpha Wrangler")  # (one wording: as many requests as the one by place)
    assert hourly[0] == ordinary[0] == ["POST"] * (3 if status == 429 else 1)
    assert hourly[1]["Hourly Co"].replace("hourlyco", "plainco") == ordinary[1]["Plain Co"]
    assert hourly[1]["Hourly Co"].startswith(f"SearchError: HTTP {status} from https://hourlyco.wd1.")


def test_an_hourly_employer_has_three_minutes_and_the_others_two(monkeypatch):
    seen: list[float] = []
    real = search_module._within

    async def within(coro, seconds):
        seen.append(seconds)
        return await real(coro, seconds)
    monkeypatch.setattr(search_module, "_within", within)
    run_companies(hourly_workday_answer([], ["Alpha Wrangler"]), [HOURLY_WD, ORDINARY_WD], SIX)
    assert sorted(seen) == [120, 180]


# ---- the mark: made when a list is loaded, never in a file

def test_an_employer_of_the_hourly_list_is_hourly_and_one_of_another_list_or_the_persons_own_is_not(tmp_path):
    from job_apply import config
    from job_apply.search import employer_lists, every_employer, is_hourly, load_companies

    hourly_names = {c["name"] for name in ("hourly-chains", "phoenix-hourly-local") for c in yaml.safe_load(
        employer_lists()[name].read_text(encoding="utf-8"))["companies"]}
    mine = {"name": "Mine Co", "hourly": True, "search": {"workday": "https://mine.wd1.myworkdayjobs.com/E"}}
    (config.home() / "companies.yaml").write_text(
        yaml.safe_dump({"lists": ["phoenix-hourly", "phoenix-metro"], "companies": [mine]}), encoding="utf-8")
    loaded = load_companies()
    marked = {c["name"] for c in loaded if is_hourly(c)}
    assert marked and marked <= hourly_names  # (the hourly list's)
    assert not is_hourly(next(c for c in loaded if c["name"] == "Mine Co"))  # (a file's `hourly` is never read)
    assert any(not is_hourly(c) for c in loaded if c["name"] not in hourly_names and c["name"] != "Mine Co")
    # the person's own employer of an hourly list's name wins, and is not hourly
    name = sorted(marked)[0]
    (config.home() / "companies.yaml").write_text(yaml.safe_dump({"lists": ["phoenix-hourly"], "companies": [
        {"name": name, "search": {"workday": "https://mine.wd1.myworkdayjobs.com/E"}}]}), encoding="utf-8")
    assert [is_hourly(c) for c in load_companies() if c["name"] == name] == [False]
    assert any(is_hourly(c) for c in every_employer())


@pytest.mark.parametrize("lists,hourly", [(["phoenix-metro", "phoenix-hourly"], True),
                                          (["phoenix-hourly", "phoenix-metro"], True), (["phoenix-metro"], False)])
def test_an_employer_on_an_hourly_list_and_another_is_hourly_whichever_is_read_first(lists, hourly):
    """Dec 15: Circle K is on the large-employers list (its head office) and has store openings; the first list read
    kept its entry, so with that list first it was never hourly (ten openings kept, searched by title). The person's
    own employer of that name is still theirs, and not hourly."""
    from job_apply import config
    from job_apply.search import is_hourly, load_companies

    (config.home() / "companies.yaml").write_text(yaml.safe_dump({"lists": lists}), encoding="utf-8")
    assert [is_hourly(c) for c in load_companies() if c["name"] == "Circle K"] == [hourly]
    (config.home() / "companies.yaml").write_text(yaml.safe_dump({"lists": lists, "companies": [
        {"name": "Circle K", "search": {"workday": "https://mine.wd1.myworkdayjobs.com/E"}}]}), encoding="utf-8")
    assert [is_hourly(c) for c in load_companies() if c["name"] == "Circle K"] == [False]


def test_no_list_file_the_plugin_ships_carries_the_mark():
    from job_apply.search import employer_lists

    for path in employer_lists(shipped=True).values():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*-?\s*hourly\s*:", text, re.M), path


@pytest.fixture
def unpaced(monkeypatch):
    """No wait between an hourly employer's requests (the pace has its own tests, on a clock)."""
    monkeypatch.setattr(search_module, "SITE_PAUSE", 0)


def test_an_opening_of_the_fifth_title_is_kept_past_ten_of_the_first_and_marked_a_title_match(unpaced):
    """The review of 0.4.48: fifteen of the first title and one of the sixth, ten kept: the ten were all the first,
    and where few were found the sixth's was marked as matched on its description."""
    titles = [f"Alpha Wrangler {i}" for i in range(15)] + ["Zeta Wrangler", "Server - Restaurant"]
    out = run_companies(hourly_workday_answer([], titles), [HOURLY_WD], SIX, limit=10, strict={"server"})
    kept = [r["title"] for r in out["results"]]
    assert len(kept) == 10 and "Zeta Wrangler" in kept and "Server - Restaurant" in kept
    assert all(r["title_match"] for r in out["results"])
    # an ordinary employer's are asked for by the first four titles only, but marked by all of them (Dec 14, 2026:
    # the 5th title's opening was marked as no match, so a few kept were the first four's alone)
    out = run_companies(hourly_workday_answer([], ["Zeta Wrangler", "Alpha Wrangler"]), [ORDINARY_WD], SIX)
    assert {r["title"]: r["title_match"] for r in out["results"]} == {"Zeta Wrangler": True, "Alpha Wrangler": True}


def test_an_hourly_employer_stopped_for_time_keeps_the_openings_read_by_then(monkeypatch, unpaced):
    """(One search by place is one call: stopped, all it had read was lost, where four searches kept the first's.)"""
    monkeypatch.setattr(search_module, "HOURLY_SECONDS", 0.4)

    async def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["offset"]:
            await asyncio.sleep(30)  # (the second page never comes)
        out = {"jobPostings": [{"title": f"Alpha Wrangler {i}", "externalPath": f"/job/X/R{i}",
                                "locationsText": "Chandler, AZ"} for i in range(20)], "total": 60}
        if not body["appliedFacets"]:
            out["facets"] = WD_FACETS
        return httpx.Response(200, json=out)
    out = run_companies(answer, [HOURLY_WD], SIX)
    assert len(out["results"]) == 20
    assert out["errors"] == {"Hourly Co": "its searches took over 0.4 s, so they were stopped; the results found by "
                                          "then are listed"}


ELSEWHERE = [{"facetParameter": "locations", "descriptor": "Locations", "values": [
    {"descriptor": "Hillsboro, OR", "id": "loc-hillsboro", "count": 300}]}]


@pytest.mark.parametrize("facets", [ELSEWHERE, None])
@pytest.mark.parametrize("query, searched", [(SIX, ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler",
                                                    "Delta Wrangler"]), ("", [""])])
def test_a_workday_site_with_no_filter_for_the_place_is_searched_by_title_as_any_other(facets, query, searched,
                                                                                       unpaced):
    """(Asked for everything with no place, a chain's site gives 400 openings from anywhere in the country.)"""
    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body)
        out = {"jobPostings": [{"title": "Alpha Wrangler", "externalPath": f"/job/X/R{body['offset'] + i}",
                                "locationsText": "Hillsboro, OR"} for i in range(20)], "total": 300}
        if facets and body["offset"] == 0:
            out["facets"] = facets
        return httpx.Response(200, json=out)
    out = run_companies(answer, [HOURLY_WD], query)
    assert not out["errors"] and not out["results"]
    by_place = [b for b in asked if b["searchText"] == ""]
    assert len(by_place) == (1 if query else len(asked))  # (one answer said there was no filter: no pages after it)
    assert list(dict.fromkeys(b["searchText"] for b in asked[1:])) == searched
    asked_plain: list[dict] = []
    asked, first = asked_plain, asked  # an ordinary employer's requests there are the same ones, less the first
    run_companies(answer, [ORDINARY_WD], query)
    assert [(b["searchText"], b["offset"]) for b in first] == [(b["searchText"], b["offset"]) for b in asked_plain]


def test_an_hourly_phenom_employer_given_no_state_is_searched_by_title_as_any_other():
    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"refineSearch": {"status": 200, "totalHits": 0, "data": {"jobs": []}}})
    company = {"name": "Hourly Phenom", "hourly": True, "search": {"phenom": {"host": "careers.example.com"}}}
    run_companies(answer, [company], SIX, location="Phoenix")
    assert [a["keywords"] for a in asked] == ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler", "Delta Wrangler"]


def test_an_ordinary_phenom_employer_asked_for_many_reads_four_pages_as_before(monkeypatch):
    monkeypatch.setattr(search_module, "PHENOM_PAGE", 2)
    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body)
        jobs = [{"jobId": f"J{i}", "reqId": f"J{i}", "title": "Alpha Wrangler", "location": "Tempe, Arizona"}
                for i in range(body["from"], body["from"] + 2)]
        return httpx.Response(200, json={"refineSearch": {"status": 200, "totalHits": 900, "data": {"jobs": jobs}}})
    company = {"name": "Plain Phenom", "search": {"phenom": {"host": "careers.example.com"}}}
    run_companies(answer, [company], "Alpha Wrangler", limit=search_module.HOURLY_FETCH)
    assert len(asked) == search_module.PHENOM_PAGES


def test_the_search_tool_reads_the_titles_of_the_persons_kinds_strictly(monkeypatch, tmp_path):
    """The desk's search and its scoring agree: the titles added for the kinds the person chose are the strict ones
    (config.kind_titles), their own titles never."""
    from job_apply import config, server

    seen: dict = {}

    async def fake(*a, **kw):
        seen.update(kw)
        return {"results": [], "errors": {}, "browser_only": [], "needs_browser": []}
    prof = config.Profile({"preferences": {"job_kinds": ["food"], "target_titles": ["Cashier"]}}, tmp_path / "p.yaml")
    monkeypatch.setattr(config.Profile, "load", classmethod(lambda cls, *a, **kw: prof))
    monkeypatch.setattr(server, "search_companies", fake)
    monkeypatch.setattr(server, "load_companies", lambda: [])
    asyncio.run(server.search_company_jobs("Cashier | Server"))
    assert "server" in seen["strict_titles"] and "cashier" not in seen["strict_titles"]


# ---- one pace for a site, whoever asks

def test_two_searches_at_once_on_one_site_keep_two_seconds_between_all_their_requests(clock):
    starts: list[tuple[str, float]] = []
    answer = posting_pages(starts, clock, 3)

    async def both():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await asyncio.gather(*(search_companies(SIX, location="AZ", client=client, companies=[HOURLY_WD])
                                   for _ in range(2)))
    asyncio.run(both())
    times = sorted(t for _, t in starts)
    assert len(times) == 2 * (2 + 3)
    assert all(b - a >= search_module.SITE_PAUSE for a, b in zip(times, times[1:])), times


def test_an_ordinary_employers_search_is_never_delayed_even_on_a_site_just_paced(clock):
    """(Onto Innovation's site is on the host TJX's is: paced with it, its search took a minute where it took
    seconds, and the two together ran past its two minutes. An ordinary employer is searched as it always was.)"""
    starts: list[tuple[str, float]] = []
    run_companies(posting_pages(starts, clock, 1), [HOURLY_WD], SIX)
    for site in (HOURLY_WD["search"], ORDINARY_WD["search"]):
        starts.clear()
        clock.sleeps.clear()
        run_companies(posting_pages(starts, clock, 3), [{**ORDINARY_WD, "search": site}], "Alpha Wrangler")
        assert len(starts) >= 4 and len({t for _, t in starts}) == 1 and clock.sleeps == []


def test_a_request_given_up_while_it_waited_leaves_no_wait_behind(clock):
    """(A search stopped for time, or Stop search, ends requests that wait their turn: the turns they had taken
    stayed taken, ten of them twenty seconds, and pressing Find jobs again added to them.)"""
    url = "https://hourlyco.wd1.myworkdayjobs.com/a"

    async def go() -> float:
        search_module.PACED.set(True)
        await search_module.pace(url)
        for _ in range(3):  # (stopped three times over)
            waiters = [asyncio.ensure_future(search_module.pace(url)) for _ in range(10)]
            await asyncio.sleep(0)
            for w in waiters:
                w.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)
        before = clock.now
        await search_module.pace(url)
        return clock.now - before
    assert asyncio.run(go()) <= search_module.SITE_PAUSE
    assert not search_module._WAITING


def test_the_pace_reads_a_site_from_an_address_however_it_is_written(clock):
    async def go() -> list:
        search_module.PACED.set(True)
        assert await search_module.pace("https://Paced.Example.com:8443/a")
        search_module.PACED.set(False)
        return [await search_module.pace(u) for u in (
            " https://paced.example.com/b\n", "https://paced.example.com:abc/", "", "not an address",
            "https://other.example.com/c")]
    assert asyncio.run(go()) == [True, True, False, False, False]  # (none raises; the last was never paced)
    assert clock.sleeps == [search_module.SITE_PAUSE] * 2  # (the two on the paced site, each in its turn)


def test_a_site_not_asked_for_an_hour_is_forgotten(clock):
    async def ask(url):
        search_module.PACED.set(True)
        await search_module.pace(url)
    asyncio.run(ask("https://old.example.com/a"))
    clock.now += search_module.SITES_KEPT + 1
    asyncio.run(ask("https://new.example.com/a"))
    assert list(search_module._SITES) == ["new.example.com"]


# ---- an hourly employer's openings nearest home first

def wrangler_openings(where_by_index: dict[int, str], count: int = 15, default: str = "Glendale, AZ"):
    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        out = {"jobPostings": [{"title": f"Alpha Wrangler {i}", "externalPath": f"/job/X/R{i}",
                                "locationsText": where_by_index.get(i, default)} for i in range(count)],
               "total": count}
        if body["offset"] == 0 and not body["appliedFacets"]:
            out["facets"] = WD_FACETS
        return httpx.Response(200, json=out)
    return answer


def run_near(answer, companies, near, limit=10, query="Alpha Wrangler"):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies(query, location="AZ", client=client, companies=companies, limit=limit,
                                          near=near)
    return asyncio.run(go())


def chandler():
    from job_apply import places

    return next(t for t in places.known()["chandler"] if t.state == "AZ")


def test_an_hourly_employers_nearest_opening_is_kept_though_the_site_lists_it_twelfth(unpaced):
    answer = wrangler_openings({11: "Chandler, AZ"})
    kept = {r["title"] for r in run_near(answer, [HOURLY_WD], chandler())["results"]}
    assert "Alpha Wrangler 11" in kept and len(kept) == 10
    kept = {r["title"] for r in run_near(answer, [HOURLY_WD], None)["results"]}  # (no home town: the site's order)
    assert kept == {f"Alpha Wrangler {i}" for i in range(10)}


def test_a_home_town_outside_the_place_searched_orders_nothing(unpaced):
    """(A search of Arizona from a profile in Nevada kept each title's openings on the side nearest Nevada.)"""
    from job_apply import places

    vegas = places.read("Las Vegas, NV")[0][0]
    answer = wrangler_openings({11: "Kingman, AZ"}, default="Chandler, AZ")
    assert places.miles(vegas, places.read("Kingman, AZ")[0][0]) < places.miles(vegas, chandler())
    kept = {r["title"] for r in run_near(answer, [HOURLY_WD], vegas)["results"]}
    assert kept == {f"Alpha Wrangler {i}" for i in range(10)}


def test_an_opening_whose_place_isnt_known_comes_after_the_known_ones_and_is_kept_when_there_is_room(unpaced):
    answer = wrangler_openings({0: "Arizona", 1: "Glendale, AZ", 2: "Tempe, AZ", 3: "Chandler, AZ"}, count=4)
    assert {r["title"] for r in run_near(answer, [HOURLY_WD], chandler(), limit=3)["results"]} == {
        "Alpha Wrangler 1", "Alpha Wrangler 2", "Alpha Wrangler 3"}
    assert len(run_near(answer, [HOURLY_WD], chandler(), limit=4)["results"]) == 4


def test_each_title_in_turn_is_nearest_first_then_unplaced_and_ties_keep_the_sites_order():
    from job_apply.search import Listing, _each_title_in_turn

    miles = {"a": 9.0, "b": None, "c": 2.0, "d": 2.0, "e": None}
    found = [Listing("Co", f"Alpha Wrangler {k}", f"https://x/{k}", location=k) for k in "abcde"]
    ordered = _each_title_in_turn(found, "Alpha Wrangler", (), lambda x: miles[x.location])
    assert [x.location for x in ordered] == ["c", "d", "a", "b", "e"]
    assert [x.location for x in _each_title_in_turn(found, "Alpha Wrangler", ())] == list("abcde")


def test_an_ordinary_employers_order_doesnt_change_with_a_home_town_given(unpaced):
    answer = wrangler_openings({11: "Chandler, AZ"})
    kept = [r["title"] for r in run_near(answer, [ORDINARY_WD], chandler(), limit=10)["results"]]
    plain = [r["title"] for r in run_near(answer, [ORDINARY_WD], None, limit=10)["results"]]
    assert kept == plain and "Alpha Wrangler 11" not in kept


def test_the_tool_passes_the_home_town_when_the_profile_has_one_and_none_when_it_has_none(srv, job_apply_home,
                                                                                         monkeypatch):
    import job_apply.server as server

    seen: list = []

    async def fake(query, names, location, limit, **kw):
        seen.append(kw["near"])
        return {"results": [], "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    asyncio.run(server.search_company_jobs("field service"))
    assert seen[-1] is not None and seen[-1].name == "Chandler"
    path = job_apply_home / "profile.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("city: Chandler", "city: ''"), encoding="utf-8")
    asyncio.run(server.search_company_jobs("field service"))
    assert seen[-1] is None


def test_the_search_tool_still_searches_with_a_profile_that_cant_be_read(srv, job_apply_home, monkeypatch):
    """(0.4.48 read the profile for the kinds' titles: a typo in it then refused every search, where a search with no
    distance asked for needs nothing of the profile.)"""
    import job_apply.server as server

    seen: list = []

    async def fake(query, names, location, limit, **kw):
        seen.append((kw["near"], set(kw["strict_titles"])))
        return {"results": [], "errors": {}, "browser_only": []}

    monkeypatch.setattr(server, "search_companies", fake)
    (job_apply_home / "profile.yaml").write_text("personal: [unclosed\n", encoding="utf-8")
    asyncio.run(server.search_company_jobs("field service"))
    assert seen == [(None, set())]
    # only a profile that can't be read: a fault in reading the kinds' titles is never passed over in silence
    (job_apply_home / "profile.yaml").write_text("personal: {}\n", encoding="utf-8")
    monkeypatch.setattr(server.config, "kind_titles", lambda prof: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        asyncio.run(server.search_company_jobs("field service"))


# ---- a few hours' keep of what an hourly employer's site answered by place (search._Keep)

@pytest.fixture
def wall(monkeypatch):
    """The wall clock the keep reads (search._today), which a test moves."""
    state = SimpleNamespace(now=1_700_000_000.0)
    monkeypatch.setattr(search_module, "_today", lambda: state.now)
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    return state


def run_kept(answer, companies=(HOURLY_WD,), query=SIX, location="AZ", **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies(query, location=location, client=client, companies=list(companies), **kw)
    return asyncio.run(go())


def recording(titles):
    """A Workday answer that notes each request as (method, its body), and the list of them."""
    asked: list[tuple[str, dict | None]] = []
    inner = hourly_workday_answer([], titles)

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.method, json.loads(request.content) if request.content else None))
        return inner(request)
    return answer, asked


KEPT_TITLES = ["Alpha Wrangler", "Zeta Wrangler", "Unrelated Clerk", "Server - Restaurant"]


def kept_file():
    from job_apply import config

    return config.by_place_path()


def assert_kept_file_is_valid():
    raw = json.loads(kept_file().read_text(encoding="utf-8"))
    assert isinstance(raw, dict) and raw
    for entry in raw.values():
        assert set(entry) == {"at", "listings"}
        for item in entry["listings"]:
            search_module.Listing(**item)
    return raw


def test_a_second_search_by_place_within_the_day_asks_the_site_nothing_and_gives_the_same_rows(wall, unpaced):
    answer, asked = recording(KEPT_TITLES)
    first = run_kept(answer)
    assert asked and kept_file().exists()
    sent = len(asked)
    wall.now += 3600
    again = run_kept(answer)
    assert len(asked) == sent and again == first and first["results"]
    # (another set of titles is kept from the same answer, by its own titles)
    other = run_kept(answer, query="Zeta Wrangler | Beta Wrangler")
    assert len(asked) == sent
    assert [r["title"] for r in other["results"] if r["title_match"]] == ["Zeta Wrangler"]
    fresh = run_kept(answer, query="Zeta Wrangler | Beta Wrangler", fresh=True)
    assert len(asked) > sent and fresh == other


def test_the_keep_is_used_for_a_day_and_not_when_it_is_older_or_dated_in_the_future(wall, unpaced):
    answer, asked = recording(KEPT_TITLES)
    run_kept(answer)
    sent = len(asked)
    wall.now += search_module.BY_PLACE_KEPT - 1
    run_kept(answer)
    assert len(asked) == sent
    wall.now += 2
    run_kept(answer)
    assert len(asked) == 2 * sent - 1  # (past the keep's hours: asked again, by the place filter still known)
    wall.now -= 100  # (a clock set back: the entry is dated ahead)
    config.site_facts_path().unlink()
    run_kept(answer)
    assert len(asked) == 3 * sent - 1
    assert_kept_file_is_valid()


def _stopped_for_time(monkeypatch):
    monkeypatch.setattr(search_module, "HOURLY_SECONDS", 0.4)

    async def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["offset"]:
            await asyncio.sleep(30)
        out = {"jobPostings": [{"title": f"Alpha Wrangler {i}", "externalPath": f"/job/X/R{i}",
                                "locationsText": "Chandler, AZ"} for i in range(20)], "total": 60}
        if not body["appliedFacets"]:
            out["facets"] = WD_FACETS
        return httpx.Response(200, json=out)
    return answer


def _no_filter(monkeypatch):
    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        out = {"jobPostings": [{"title": "Alpha Wrangler", "externalPath": f"/job/X/R{body['offset'] + i}",
                                "locationsText": "Hillsboro, OR"} for i in range(20)], "total": 300}
        if body["offset"] == 0:
            out["facets"] = ELSEWHERE
        return httpx.Response(200, json=out)
    return answer


@pytest.mark.parametrize("how", ["time", "500", "403", "429", "no filter"])
def test_a_search_that_was_not_a_whole_answer_by_place_keeps_nothing(how, wall, unpaced, monkeypatch):
    if how == "time":
        inner = _stopped_for_time(monkeypatch)
    elif how == "no filter":
        inner = _no_filter(monkeypatch)
    else:
        inner = lambda request: httpx.Response(int(how))  # noqa: E731
    seen: list[list[tuple[str, str]]] = []

    async def answer(request: httpx.Request):
        seen[-1].append((request.method, request.content.decode()))
        got = inner(request)
        return await got if asyncio.iscoroutine(got) else got
    for _ in range(2):
        seen.append([])
        config.site_facts_path().unlink(missing_ok=True)  # (what it said of its filters is kept apart)
        run_kept(answer)
    assert seen[0] and seen[0] == seen[1]  # (the second asked the site all the first did)
    assert not kept_file().exists()


def test_an_answer_with_no_openings_that_finished_cleanly_is_kept(wall, unpaced):
    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"refineSearch": {"status": 200, "totalHits": 0, "data": {"jobs": []}}})
    company = {"name": "Hourly Phenom", "hourly": True, "search": {"phenom": {"host": "careers.example.com"}}}
    assert run_kept(answer, [company])["results"] == []
    sent = len(asked)
    assert sent and run_kept(answer, [company])["results"] == [] and len(asked) == sent
    assert list(assert_kept_file_is_valid().values())[0]["listings"] == []


def test_a_keep_that_cannot_be_read_is_passed_over_and_written_again_whole(wall, unpaced):
    answer, asked = recording(KEPT_TITLES)
    first = run_kept(answer)
    good = json.loads(kept_file().read_text(encoding="utf-8"))
    sent = len(asked)
    key = next(iter(good))
    bad_field = json.loads(json.dumps(good))
    bad_field[key]["listings"][0]["from_an_older_version"] = 1
    no_notes = json.loads(json.dumps(good))
    no_notes[key]["listings"][0]["notes"] = None  # (the review: a search then failed outright)
    for n, damaged in enumerate(["{not json", "￾\x00", json.dumps([1, 2]), json.dumps({key: "x"}),
                                 json.dumps({key: {"at": "never", "listings": []}}), json.dumps(bad_field),
                                 json.dumps(no_notes)], 1):
        kept_file().write_text(damaged, encoding="utf-8")
        config.site_facts_path().unlink()
        again = run_kept(answer)
        assert len(asked) == sent * (n + 1) and again == first
        assert_kept_file_is_valid()
    kept_file().write_bytes(b"\xff\xfe\x00bad")  # (not UTF-8 at all)
    config.site_facts_path().unlink()
    assert run_kept(answer) == first and len(asked) == sent * 9
    assert_kept_file_is_valid()
    assert not list(kept_file().parent.glob("*.tmp"))


def test_the_keep_is_shorter_than_the_desks_own_search_every_twelve_hours():
    """(Kept a day, the desk's search by itself every 12 hours asked an hourly employer's site nothing every second
    time, and a new opening at a store took a day to show.)"""
    page = (Path(search_module.__file__).parent / "static" / "desk.html").read_text(encoding="utf-8")
    assert "const STALE_SEARCH = 12 * 3600;" in page
    assert search_module.BY_PLACE_KEPT <= 12 * 3600 / 2


def test_the_keep_is_written_through_the_desks_all_or_nothing_write(wall, unpaced, monkeypatch):
    """(A temp file of one fixed name is shared by the desk and Claude's tool writing at once: one's half file
    could be moved into place by the other. config.write_text_atomic's is each writer's own.)"""
    from job_apply import config

    written: list[Path] = []
    real = config.write_text_atomic

    def write(path, text):
        written.append(path)
        real(path, text)
    monkeypatch.setattr(config, "write_text_atomic", write)
    run_kept(recording(KEPT_TITLES)[0])
    assert written == [config.site_facts_path(), kept_file()] and not list(kept_file().parent.glob("*.tmp"))
    assert_kept_file_is_valid()


def test_an_employer_with_several_sites_keeps_nothing(wall, unpaced):
    """(One of its sites down and the other answering reads as an answer with no failure: kept, the half was served
    for hours after both were back.)"""
    two = {**HOURLY_WD, "search": {"workday": [HOURLY_WD["search"]["workday"],
                                               "https://hourlyco.wd1.myworkdayjobs.com/Stores"]}}
    answer, asked = recording(KEPT_TITLES)
    first = run_kept(answer, companies=(two,))
    sent = len(asked)
    config.site_facts_path().unlink()
    assert sent and run_kept(answer, companies=(two,)) == first and len(asked) == 2 * sent
    assert not kept_file().exists()


def test_two_employers_on_one_site_each_get_their_own_rows_from_the_keep(wall, unpaced):
    """(What is kept is copied each time it is used: keep_listings writes the employer and its notes on a row.)"""
    answer, asked = recording(KEPT_TITLES)
    both = (HOURLY_WD, {**HOURLY_WD, "name": "Hourly Too"})
    first = run_kept(answer, companies=both)
    sent = len(asked)
    for _ in range(2):
        again = run_kept(answer, companies=both)
        assert again == first and len(asked) == sent
    assert {r["company"] for r in again["results"]} == {"Hourly Co", "Hourly Too"}
    assert len(again["results"]) == 2 * len([r for r in again["results"] if r["company"] == "Hourly Co"])


def test_in_practice_mode_and_with_fresh_nothing_is_read_or_written(wall, unpaced, monkeypatch):
    answer, asked = recording(KEPT_TITLES)
    run_kept(answer, fresh=True)
    assert not kept_file().exists()
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    run_kept(answer)
    assert not kept_file().exists()
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT")
    run_kept(answer)  # (one that is fresh and exists)
    before, sent = kept_file().read_bytes(), len(asked)
    run_kept(answer, fresh=True)
    assert len(asked) > sent
    sent = len(asked)
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    run_kept(answer)
    assert len(asked) > sent and kept_file().read_bytes() == before


def test_an_ordinary_employer_and_an_hourly_one_given_no_place_keep_nothing(wall, unpaced):
    answer, asked = recording(KEPT_TITLES)
    run_kept(answer, [ORDINARY_WD])
    run_kept(answer, [HOURLY_WD], location=None)
    assert asked and not kept_file().exists()


def test_a_kept_answer_waits_on_no_pace_and_its_postings_are_still_read_in_the_sites_turn(clock, wall):
    starts: list[tuple[str, float]] = []
    answer = posting_pages(starts, clock, 3)
    first = run_kept(answer)
    assert starts and search_module._SITES
    sent, slept = len(starts), list(clock.sleeps)
    search_module._SITES.clear()  # (the desk started again: no site paced yet)
    again = run_kept(answer)
    assert len(starts) == sent and clock.sleeps == slept and again == first
    # the postings read after it (recommend) are read in the site's turn all the same: the first at once, the
    # second two seconds on (served from the keep, the site was paced by no request, and six were read at once)

    async def reads() -> list[bool]:
        return [await search_module.pace(r["url"]) for r in again["results"][:2]]
    assert asyncio.run(reads()) == [True, True] and clock.sleeps == slept + [search_module.SITE_PAUSE]


def test_the_keep_holds_only_the_key_the_time_and_the_listings(wall, unpaced):
    run_kept(recording(KEPT_TITLES)[0])
    raw = json.loads(kept_file().read_bytes().decode("utf-8"))
    (key, entry), = raw.items()
    form, kind, site, terms = json.loads(key)
    assert form == search_module.KEEP_FORM  # (another version's way of reading a site isn't served from the keep)
    assert kind == "workday" and json.loads(site) == HOURLY_WD["search"]["workday"]
    assert terms == sorted(terms) and "az" in terms
    assert entry["at"] == wall.now and set(entry) == {"at", "listings"}
    assert "Hourly Co" not in key and "Wrangler" not in key
    assert {item["title"] for item in entry["listings"]} == set(KEPT_TITLES)
    assert all(set(item) == set(search_module.asdict(search_module.Listing("", "", ""))) for item in entry["listings"])


# ---- an hourly Oracle employer: asked once, by the state's own place value

HOURLY_ORACLE = {"name": "Hourly Oracle Co", "hourly": True,
                 "search": {"oracle": {"host": "example.fa.us2.oraclecloud.com", "site": "CX_1"}}}
ORDINARY_ORACLE = {"name": "Plain Oracle Co", "search": {"oracle": {"host": "plain.fa.us2.oraclecloud.com",
                                                                    "site": "CX_1"}}}
ORACLE_FACET = [{"Id": 300000000001, "Name": "United States", "TotalCount": 900},
                {"Id": 300000000002, "Name": "Phoenix, AZ, United States", "TotalCount": 90},
                {"Id": 300000000003, "Name": "CA, United States", "TotalCount": 200},
                {"Id": 300000000004, "Name": "AZ, United States", "TotalCount": 620},
                {"Id": 300000000005, "Name": "Mesa, AZ, United States", "TotalCount": 30}]
ORACLE_AZ_ID = "300000000004"
AZ_WHERE = "Chandler, AZ, United States"


def hourly_oracle_answer(asked: list[str], titles: list[str], facet=ORACLE_FACET, total: int | None = None,
                         where: str = "Chandler, AZ, United States", applies: bool = True):
    """An Oracle site: the first answer lists its places (and an opening of its own, in the place: never one of the
    answer's); with a place applied, its requisitions (all of `titles`, or `total` of them, as many a page as asked)
    and the place
    it applied (SelectedLocationsFacet, as the real site says it); a site that doesn't apply the place (`applies`
    off) answers that request with openings from anywhere and names no place."""
    count = len(titles) if total is None else total

    def answer(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        asked.append(re.search(r"finder=(.*)", url).group(1))  # type: ignore[union-attr]
        m = re.search(r"offset=(\d+),", url)
        start = int(m.group(1)) if m else 0
        if "selectedLocationsFacet" not in url and "keyword=" not in url:  # (the first: no place, no title)
            return httpx.Response(200, json={"items": [{"TotalJobsCount": 4000, "locationsFacet": facet,
                                                        "requisitionList": [{"Id": "9", "Title": "Alpha Wrangler",
                                                                             "PrimaryLocation": where}]}]})
        placed = re.search(r"selectedLocationsFacet=([^,]*),", url)
        if placed and not applies:
            return httpx.Response(200, json={"items": [{"TotalJobsCount": 4000, "requisitionList": [
                {"Id": str(5000 + n), "Title": "Alpha Wrangler", "PrimaryLocation": "Austin, TX, United States"}
                for n in range(25)]}]})
        reqs = [{"Id": str(1000 + n), "Title": titles[n % len(titles)], "PrimaryLocation": where,
                 "PostedDate": "2026-12-01"}
                for n in range(start, min(start + int(re.search(r"limit=(\d+)", url)[1]), count))]  # type: ignore
        item: dict = {"TotalJobsCount": count, "requisitionList": reqs}
        if placed:
            item["SelectedLocationsFacet"] = unquote(placed.group(1))
        return httpx.Response(200, json={"items": [item]})
    return answer


def test_an_hourly_oracle_employer_is_asked_once_by_the_states_place_and_kept_by_all_the_titles(unpaced):
    asked: list[str] = []
    titles = ["Epsilon Wrangler II", "Zeta Wrangler - Nights", "Alpha Wrangler", "Unrelated Clerk"]
    out = run_companies(hourly_oracle_answer(asked, titles), [HOURLY_ORACLE], SIX)
    assert not out["errors"]
    assert len(asked) == 2 and "selectedLocationsFacet" not in asked[0]
    assert f"limit=200,selectedLocationsFacet={ORACLE_AZ_ID},sortBy=POSTING_DATES_DESC" in asked[1]
    assert not any("keyword" in a for a in asked)  # (no title asked for: not as a keyword, not as an empty one)
    assert sorted(r["title"] for r in out["results"]) == ["Alpha Wrangler", "Epsilon Wrangler II",
                                                          "Zeta Wrangler - Nights"]


@pytest.mark.parametrize("location", ["AZ", "Phoenix, AZ", "Phoenix"])
def test_an_hourly_oracle_employers_place_is_the_states_not_a_towns_or_the_countrys(location, unpaced):
    asked: list[str] = []
    run_companies(hourly_oracle_answer(asked, ["Alpha Wrangler"]), [HOURLY_ORACLE], SIX, location=location)
    placed = [a for a in asked if "selectedLocationsFacet" in a]  # (a town of the place given: its state's value)
    assert placed and all(f"selectedLocationsFacet={ORACLE_AZ_ID}," in a for a in placed)


@pytest.mark.parametrize("facet, location, where", [
    ([{"Id": 1, "Name": "CA, United States", "TotalCount": 5},
      {"Id": 2, "Name": "Phoenix, AZ, United States"}], "AZ", AZ_WHERE),
    ([{"Id": 1, "Name": "United States", "TotalCount": 5}], "AZ", AZ_WHERE),
    ([{"Id": 1, "Name": "Arizona", "TotalCount": 5}, {"Id": 2, "Name": "AZ", "TotalCount": 5},
      {"Id": 3, "Name": "AZ, US", "TotalCount": 5}], "AZ", AZ_WHERE),  # (not the state within the United States)
    (None, "AZ", AZ_WHERE)])
def test_an_hourly_oracle_site_with_no_value_for_the_place_is_searched_by_title_as_any_other(facet, location, where,
                                                                                            unpaced):
    asked: list[str] = []
    out = run_companies(hourly_oracle_answer(asked, ["Alpha Wrangler"], facet=facet, where=where), [HOURLY_ORACLE],
                        SIX, location=location)
    assert not out["errors"] and [r["title"] for r in out["results"]] == ["Alpha Wrangler"]
    assert "selectedLocationsFacet" not in "".join(asked[1:]) and "keyword=" not in asked[0]
    assert all("keyword=%22" in a for a in asked[1:]) and len(asked) > 1


@pytest.mark.parametrize("total, by_place", [(200, False), (201, True)])
def test_an_ordinary_oracle_employer_is_asked_by_place_only_where_a_title_finds_more_than_one_answer(unpaced, total,
                                                                                                    by_place):
    asked: list[str] = []
    out = run_companies(hourly_oracle_answer(asked, ["Alpha Wrangler"], total=total), [ORDINARY_ORACLE],
                        "Alpha Wrangler | Beta Wrangler")
    assert {r["title"] for r in out["results"]} == {"Alpha Wrangler"}
    # each title once, wherever its openings are; after the first, the site's places and the state's two pages
    titled = [a for a in asked if "keyword=%22" in a]
    assert len(titled) == 2 and all("limit=200," in a and "offset" not in a for a in titled)
    assert len(asked) == (5 if by_place else 2)
    assert (f"limit=200,selectedLocationsFacet={ORACLE_AZ_ID}," in asked[2]) is True if by_place else True


def test_an_oracle_employer_is_read_to_its_total_and_its_newest_past_eight_pages(unpaced):
    asked: list[str] = []
    run_companies(hourly_oracle_answer(asked, ["Alpha Wrangler"], total=500), [HOURLY_ORACLE], SIX, limit=10)
    assert len(asked) == 1 + 3 and "offset=400," in asked[-1]  # (the places, then 500 openings in three pages)
    asked.clear()
    other = {**HOURLY_ORACLE, "search": {"oracle": {"host": "other.fa.us2.oraclecloud.com", "site": "CX_1"}}}
    run_companies(hourly_oracle_answer(asked, ["Alpha Wrangler"], total=1700), [other], "Alpha Wrangler", limit=10)
    # (the two newest pages, 0.4.87's, hold as many of the titles as are kept: enough)
    assert [a for a in asked[1:] if "selectedLocationsFacet" not in a] == [] and len(asked) == 1 + 2
    asked.clear()
    other["search"] = {"oracle": {"host": "third.fa.us2.oraclecloud.com", "site": "CX_1"}}
    run_companies(hourly_oracle_answer(asked, ["Clerk"], total=1700), [other], SIX, limit=10)
    assert len([a for a in asked if "selectedLocationsFacet" in a]) == 2 and any("keyword=%22" in a for a in asked)


def test_an_hourly_oracle_employers_requests_start_two_seconds_apart(clock):
    asked: list[str] = []
    starts: list[float] = []
    inner = hourly_oracle_answer(asked, ["Alpha Wrangler"], total=460)

    def answer(request: httpx.Request) -> httpx.Response:
        starts.append(clock.now)
        return inner(request)
    out = run_companies(answer, [HOURLY_ORACLE], SIX, limit=100)
    assert len(starts) == 1 + 3 and len(out["results"]) == 100
    assert all(b - a >= search_module.SITE_PAUSE for a, b in zip(starts, starts[1:])), starts


def test_a_second_search_of_an_hourly_oracle_employer_asks_the_site_nothing(wall, unpaced):
    asked: list[str] = []
    inner = hourly_oracle_answer(asked, ["Alpha Wrangler", "Zeta Wrangler"])
    first = run_kept(inner, companies=(HOURLY_ORACLE,))
    sent = len(asked)
    assert sent == 2 and first["results"]
    wall.now += 3600
    again = run_kept(inner, companies=(HOURLY_ORACLE,))
    assert len(asked) == sent and again == first


def test_an_hourly_oracle_employer_stopped_for_time_keeps_the_openings_read_by_then(monkeypatch, unpaced):
    monkeypatch.setattr(search_module, "HOURLY_SECONDS", 0.4)
    inner = hourly_oracle_answer([], ["Alpha Wrangler"], total=260)

    async def answer(request: httpx.Request) -> httpx.Response:
        if "offset=200," in str(request.url):
            await asyncio.sleep(30)  # (the second page never comes)
        return inner(request)
    out = run_companies(answer, [HOURLY_ORACLE], SIX, limit=100)
    assert len(out["results"]) == 100
    assert out["errors"] == {"Hourly Oracle Co": "its searches took over 0.4 s, so they were stopped; the results "
                                                 "found by then are listed"}


def test_an_hourly_oracle_site_that_does_not_apply_the_place_is_searched_by_title(wall, unpaced):
    """Nothing said a site had applied the place it was asked for (the review of the Oracle search by place): one that
    ignores it answered with the newest openings of the whole country, 400 of them read, none in the place, no
    search by title after, and that empty answer kept six hours. The answer says which place it applied
    (SelectedLocationsFacet); one that doesn't say the place asked for is searched by title, and nothing is kept."""
    asked: list[str] = []
    inner = hourly_oracle_answer(asked, ["Alpha Wrangler"], applies=False)
    out = run_kept(inner, companies=(HOURLY_ORACLE,))
    assert not out["errors"] and [r["title"] for r in out["results"]] == ["Alpha Wrangler"]
    assert [("selectedLocationsFacet" in a, "keyword=" in a) for a in asked[:3]] == [(False, False), (True, False),
                                                                                     (False, True)]
    assert sum("selectedLocationsFacet" in a for a in asked) == 1  # (one page of it, not sixteen)
    sent = len(asked)
    run_kept(inner, companies=(HOURLY_ORACLE,))
    again = asked[sent:]  # (no openings kept; that the site didn't apply the place is, for a week)
    assert again and all("keyword=%22" in a for a in again)


@pytest.mark.parametrize("location", ["AZ, NV", "Springfield", "Remote"])
def test_an_hourly_oracle_employer_given_no_one_state_is_searched_by_title_with_no_request_more(location, unpaced):
    """A place that names two states, or none, has no one value among the site's places: searched by title as any
    other, without the first request that only reads the places (it would be one request for nothing)."""
    asked: list[str] = []
    run_companies(hourly_oracle_answer(asked, ["Alpha Wrangler"]), [HOURLY_ORACLE], SIX, location=location)
    assert asked and all("keyword=%22" in a and "selectedLocationsFacet" not in a for a in asked)


def test_an_hourly_oracle_employers_state_is_the_one_in_the_united_states_and_its_id_goes_in_whole(unpaced):
    """Georgia the country, listed before Georgia the state, was taken for it; and a site's id was written into the
    request as it came (an id holding a comma would have been read as another part of the request)."""
    asked: list[str] = []
    facet = [{"Id": 1, "Name": "Georgia", "TotalCount": 9}, {"Id": "2,x=y", "Name": "GA, United States"}]
    out = run_companies(hourly_oracle_answer(asked, ["Alpha Wrangler"], facet=facet,
                                             where="Atlanta, GA, United States"), [HOURLY_ORACLE], SIX,
                        location="GA")
    assert "selectedLocationsFacet=2%2Cx%3Dy,sortBy=" in asked[1] and len(asked) == 2
    assert [r["title"] for r in out["results"]] == ["Alpha Wrangler"]


def test_an_hourly_oracle_employer_searched_by_title_after_all_is_still_paced(clock):
    asked: list[str] = []
    starts: list[float] = []
    inner = hourly_oracle_answer(asked, ["Alpha Wrangler"], facet=None)

    def answer(request: httpx.Request) -> httpx.Response:
        starts.append(clock.now)
        return inner(request)
    run_companies(answer, [HOURLY_ORACLE], SIX)
    assert len(starts) > 2 and "keyword=" in asked[-1]
    assert all(b - a >= search_module.SITE_PAUSE for a, b in zip(starts, starts[1:])), starts


# ------------------------------------------ an hourly employer on a NEOGOV board: read once, kept by every title

NEOGOV_TITLES = "Alpha Wrangler | Beta Wrangler | Gamma Wrangler | Delta Wrangler | custodian | maintenance worker"
HOURLY_NEOGOV = {"name": "City of Example", "hourly": True, "search": {"neogov": "example"}}
PLAIN_NEOGOV = {"name": "City of Example", "search": {"neogov": "example"}}


def neogov_board_answer(asked, rows, place="Scottsdale, AZ"):
    """A board of one page, `rows` (id, title) each, in `place`; the requests' pages go in `asked`."""
    page = neogov_page("example", len(rows), [(i, t, "$20.00 Hourly") for i, t in rows], place=place)

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["page"])
        return httpx.Response(200, text=page)
    return answer


NEOGOV_ROWS = [("101", "Custodian - Stadium Operations"), ("102", "Maintenance Worker I - Sports Complex"),
               ("103", "Deputy Director"), ("104", "Librarian")]


def test_an_hourly_neogov_employer_is_read_once_and_kept_by_all_the_titles(unpaced):
    asked: list[str] = []
    out = run_companies(neogov_board_answer(asked, NEOGOV_ROWS), [HOURLY_NEOGOV], NEOGOV_TITLES)
    assert not out["errors"] and asked == ["1"]
    assert sorted(r["title"] for r in out["results"]) == ["Custodian - Stadium Operations",
                                                          "Maintenance Worker I - Sports Complex"]


def test_an_ordinary_neogov_employer_is_still_kept_by_the_first_four_titles_only():
    asked: list[str] = []
    out = run_companies(neogov_board_answer(asked, NEOGOV_ROWS), [PLAIN_NEOGOV], NEOGOV_TITLES)
    assert asked == ["1"] and out["results"] == []
    out = run_companies(neogov_board_answer(asked, NEOGOV_ROWS), [PLAIN_NEOGOV], "custodian | librarian")
    assert sorted(r["title"] for r in out["results"]) == ["Custodian - Stadium Operations", "Librarian"]


def test_an_hourly_neogov_employer_is_asked_by_place_only_where_a_place_is_searched():
    assert search_module.by_place(HOURLY_NEOGOV, "neogov", ["AZ"])
    assert not search_module.by_place(HOURLY_NEOGOV, "neogov", [])
    assert not search_module.by_place(PLAIN_NEOGOV, "neogov", ["AZ"])


def test_a_second_search_of_an_hourly_neogov_employer_asks_the_site_nothing(wall, unpaced, monkeypatch):
    asked: list[str] = []
    answer = neogov_board_answer(asked, NEOGOV_ROWS)
    first = run_kept(answer, companies=(HOURLY_NEOGOV,), query=NEOGOV_TITLES)
    assert asked == ["1"] and len(first["results"]) == 2
    wall.now += 3600
    again = run_kept(answer, companies=(HOURLY_NEOGOV,), query="librarian | custodian")  # (other titles)
    assert asked == ["1"]
    assert sorted(r["title"] for r in again["results"]) == ["Custodian - Stadium Operations", "Librarian"]
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")  # (the live check always asks)
    run_kept(answer, companies=(HOURLY_NEOGOV,), query=NEOGOV_TITLES)
    assert asked == ["1", "1"]


def test_an_hourly_neogov_openings_in_another_state_are_left_out(unpaced):
    asked: list[str] = []
    out = run_companies(neogov_board_answer(asked, NEOGOV_ROWS, place="Reno, NV"), [HOURLY_NEOGOV], NEOGOV_TITLES)
    assert out["results"] == []
    out = run_companies(neogov_board_answer(asked, NEOGOV_ROWS, place="Reno, NV"), [HOURLY_NEOGOV], NEOGOV_TITLES,
                        location="NV")
    assert len(out["results"]) == 2


# ------------------------------------------------------------------ a Workday data centre that refuses (429)
WD1_A, WD1_B = "https://acme.wd1.myworkdayjobs.com/x", "https://other.wd1.myworkdayjobs.com/y"
WD5 = "https://third.wd5.myworkdayjobs.com/z"


@pytest.mark.parametrize("host, centre", [
    ("acme.wd1.myworkdayjobs.com", "wd1.myworkdayjobs.com"), ("ACME.WD12.MyWorkdayJobs.com", "wd12.myworkdayjobs.com"),
    ("wd5.myworkdaysite.com", "wd5.myworkdaysite.com"),
    ("x.wd1.myworkdayjobs.com.evil.example", ""), ("wd1.myworkdayjobs.com.example", ""), ("wd1.myworkdayjobs.com", ""),
    ("a.b.wd1.myworkdayjobs.com", ""), ("xwd1.myworkdayjobs.com", ""), ("acme.wd.myworkdayjobs.com", ""),
    ("acme.wd1.myworkdayjobs.co", ""), ("acme.wd1.myworkdaysite.com", ""), ("jobs.example.com", ""), ("", "")])
def test_a_workday_data_centre_is_read_from_exactly_its_hosts(host, centre):
    assert search_module.workday_centre(host) == centre


def test_a_data_centre_that_never_refused_is_asked_as_it_always_was(clock):
    async def body():
        for url in (WD1_A, WD1_B, WD1_A, WD5, "https://jobs.example.com/a"):
            assert await search_module.pace(url) is False

    asyncio.run(body())
    assert clock.sleeps == [] and not search_module._LIMITED and not search_module._RESTS


def test_a_429_rests_its_data_centre_and_paces_it_from_then_on_and_no_other(clock):
    starts: list[tuple[str, float]] = []

    async def one(url):
        await search_module.pace(url)
        starts.append((url, clock.now))

    async def body():
        search_module.rest_workday(WD1_A)
        await asyncio.gather(one(WD1_A), one(WD1_B), one(WD1_A), one(WD5), one("https://jobs.example.com/a"))

    asyncio.run(body())
    rest, pause = search_module.WORKDAY_REST, search_module.WORKDAY_PAUSE
    wd1 = [t for u, t in starts if ".wd1." in u]
    # (in the order they came, the first when the rest ends and the others a pause apart)
    assert [u for u, _ in starts if ".wd1." in u] == [WD1_A, WD1_B, WD1_A]
    assert wd1 == pytest.approx([rest, rest + pause, rest + 2 * pause])
    assert [t for u, t in starts if ".wd1." not in u] == [0.0, 0.0]


@pytest.mark.parametrize("asked, rested", [(None, "REST"), (3.0, 3.0), (0.0, 1.0), (60.0, 60.0), (3600.0, "MOST")])
def test_a_rest_lasts_what_the_site_asked_within_bounds(clock, asked, rested):
    search_module.rest_workday(WD1_A, asked)
    want = {"REST": search_module.WORKDAY_REST, "MOST": search_module.WORKDAY_REST_MOST}.get(rested, rested)
    assert search_module._RESTS["wd1.myworkdayjobs.com"] == pytest.approx(want)


def test_a_second_429_never_shortens_a_rest_and_another_address_rests_nothing(clock):
    search_module.rest_workday(WD1_A, 60.0)
    search_module.rest_workday(WD1_B, 2.0)
    search_module.rest_workday("https://jobs.example.com/a")
    search_module.rest_workday("https://x.wd1.myworkdayjobs.com.evil.example/a")
    assert search_module._RESTS == {"wd1.myworkdayjobs.com": pytest.approx(60.0)}


def test_a_rest_begun_while_requests_wait_keeps_their_order(clock):
    """The review of Dec 17: the requests that had waited longest went to the back of the line after a rest."""
    order: list[int] = []

    async def one(i):
        await search_module.pace(WD1_A)
        order.append(i)

    async def body():
        search_module.rest_workday(WD1_A, 1.0)
        tasks = [asyncio.ensure_future(one(i)) for i in range(6)]
        for _ in range(5):
            await asyncio.sleep(0)
        search_module.rest_workday(WD1_B, 9.0)  # (a longer rest, while all six wait)
        await asyncio.gather(*tasks)

    asyncio.run(body())
    assert order == [0, 1, 2, 3, 4, 5] and clock.now >= 9.0


def test_an_hourly_employers_two_seconds_never_hold_the_data_centres_other_employers(clock):
    """The review of Dec 17: one start was kept for the site and the data centre, so an hourly employer's next
    request, two seconds on, held every other tenant of the data centre behind it."""
    ordinary: list[float] = []

    async def hourly():
        search_module.PACED.set(True)
        for _ in range(4):
            await search_module.pace(WD1_A)

    async def other():
        for _ in range(8):
            await search_module.pace(WD1_B, False)
            ordinary.append(clock.now)

    async def body():
        search_module.rest_workday(WD1_A, 1.0)
        await asyncio.gather(asyncio.ensure_future(hourly()), asyncio.ensure_future(other()))

    asyncio.run(body())
    # (eight of its own and at most four of the hourly employer's ahead of them, a pause each, after the rest)
    assert ordinary[-1] <= 1.0 + 12 * search_module.WORKDAY_PAUSE + 0.01


def test_a_request_stopped_while_it_waits_leaves_the_line(clock):
    async def body():
        search_module.rest_workday(WD1_A, 10.0)
        stopped = [asyncio.ensure_future(search_module.pace(WD1_A)) for _ in range(50)]
        for _ in range(3):
            await asyncio.sleep(0)
        for t in stopped:
            t.cancel()
        await asyncio.gather(*stopped, return_exceptions=True)
        await search_module.pace(WD1_B)

    asyncio.run(body())
    assert clock.now == pytest.approx(10.0)  # (the rest, and no turn of the fifty that left)


def _always(status: int, calls: list[str], headers: dict | None = None):
    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(status, headers=headers or {})
    return answer


@pytest.mark.parametrize("url", [WD1_A, "https://jobs.example.com/a"])
def test_a_refused_request_gets_the_tries_it_always_did(clock, url):
    calls: list[str] = []

    async def body():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_always(429, calls))) as client:
            return await search_module._send(client, "GET", url)

    assert asyncio.run(body()).status_code == 429 and len(calls) == 3
    assert bool(search_module._RESTS) is (".wd1." in url)
    if ".wd1." in url:  # (each try after the first waited out the rest the one before it began)
        assert clock.now >= 2 * search_module.WORKDAY_REST


def test_a_long_retry_after_still_ends_the_request_and_rests_the_data_centre_that_long(clock):
    calls: list[str] = []

    async def body():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_always(429, calls, {"Retry-After": "90"}))) as c:
            return await search_module._send(c, "GET", WD1_A)

    assert asyncio.run(body()).status_code == 429 and len(calls) == 1 and clock.sleeps == []
    assert search_module._RESTS["wd1.myworkdayjobs.com"] == pytest.approx(90.0)


def test_a_data_centre_resting_longer_than_a_request_waits_is_not_asked_and_not_waited_on(clock):
    """The review of Dec 17: an employer's every wording waited out a two-minute rest, was refused and waited again,
    its slot held all the while. The request ends as the refusal it would get, with nothing sent."""
    calls: list[str] = []

    async def body():
        search_module.rest_workday(WD1_B, 90.0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(_always(200, calls))) as client:
            mine = await search_module._send(client, "POST", WD1_A, json={})
            other = await search_module._send(client, "GET", WD5)
            return mine, other

    mine, other = asyncio.run(body())
    assert mine.status_code == 429 and mine.headers["Retry-After"] == "90" and other.status_code == 200
    assert calls == [WD5] and clock.sleeps == []


def test_a_long_rest_begun_while_requests_wait_ends_them_unsent(clock):
    calls: list[str] = []

    async def body():
        search_module.rest_workday(WD1_B, 2.0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(_always(200, calls))) as client:
            tasks = [asyncio.ensure_future(search_module._send(client, "GET", WD1_A)) for _ in range(3)]
            for _ in range(5):
                await asyncio.sleep(0)
            search_module.rest_workday(WD1_B, 100.0)  # (while the three wait their turn)
            return await asyncio.gather(*tasks)

    answers = asyncio.run(body())
    assert [r.status_code for r in answers] == [429, 429, 429] and calls == []
    assert clock.now < search_module.WORKDAY_WAIT_MOST  # (none of them waited the rest out)


def test_a_data_centre_that_refuses_again_after_each_rest_is_left_longer_each_time(clock):
    centre = "wd1.myworkdayjobs.com"
    search_module.rest_workday(WD1_A)
    search_module.rest_workday(WD1_B)  # (caught in flight by the first refusal: the same rest)
    assert search_module._RESTS[centre] == pytest.approx(search_module.WORKDAY_REST)
    rests = []
    for _ in range(4):
        clock.now = search_module._RESTS[centre] + 0.5  # (asked again once the rest ended, and refused)
        search_module.rest_workday(WD1_A)
        rests.append(search_module._RESTS[centre] - clock.now)
    assert rests == pytest.approx([search_module.WORKDAY_REST * n for n in (2, 4, 8, 16)])  # (5 s: 10, 20, 40, 80)
    clock.now = search_module._RESTS[centre] + search_module.WORKDAY_AGAIN + 1  # (left in peace a while: as at first)
    search_module.rest_workday(WD1_A)
    assert search_module._RESTS[centre] - clock.now == pytest.approx(search_module.WORKDAY_REST)


def test_an_employers_requests_waiting_at_once_are_counted_once(clock):
    """The review of Dec 17: four requests of one employer in one line were credited four waits."""
    waited = [0.0, -1.0, 0.0]

    async def body():
        search_module._WAITED.set(waited)
        search_module.rest_workday(WD1_A, 4.0)
        await asyncio.gather(*(search_module.pace(WD1_A) for _ in range(4)))

    asyncio.run(body())
    assert waited[0] == pytest.approx(4.0 + 3 * search_module.WORKDAY_PAUSE) and waited[1:] == [-1.0, 0.0]


def test_a_single_try_waits_for_nothing_and_its_refusal_still_rests_the_data_centre(clock):
    calls: list[str] = []

    async def body():
        search_module.rest_workday(WD1_B, 30.0)
        token = search_module.ONE_TRY.set(True)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_always(429, calls))) as client:
                return await search_module._send(client, "GET", WD1_A)
        finally:
            search_module.ONE_TRY.reset(token)

    assert asyncio.run(body()).status_code == 429 and len(calls) == 1 and clock.sleeps == []


def test_a_wait_the_data_centre_asked_for_is_left_out_of_an_employers_time():
    """An employer's search has its seconds; the time it stood in a resting data centre's line isn't its own, and
    is given back (as much again as its own time at most). On the real clock: a second's rest."""
    async def work(own: float):
        search_module.rest_workday(WD1_A, 1.0)
        await search_module.pace(WD1_A)
        await asyncio.sleep(own)

    assert asyncio.run(search_module._within(work(0.1), 0.8)) is True  # (1 s of rest, 0.1 s of its own: inside 0.8)
    search_module._RESTS.clear()
    assert asyncio.run(search_module._within(work(5.0), 1.2)) is False  # (5 s of its own: stopped)


def test_a_posting_read_takes_its_turn_with_its_slot_in_hand_and_none_starts_in_a_rest(clock):
    """The review of Dec 17: a read took its turn, then queued for a slot, and started inside a rest begun since."""
    from job_apply import recommend

    started: list[float] = []
    slot = asyncio.Semaphore(2)

    async def reader(url):
        started.append(clock.now)
        await asyncio.sleep(2.0)
        if len(started) == 2:
            search_module.rest_workday(url, 6.0)
        raise RuntimeError("no posting")

    async def body():
        search_module.rest_workday(WD1_A, 1.0)
        await asyncio.gather(*(recommend._read({"url": WD1_A}, [(reader, WD1_A)], slot) for _ in range(6)))

    asyncio.run(body())
    rest_from, rest_to = started[1] + 2.0, started[1] + 8.0
    assert len(started) == 6 and not [t for t in started if rest_from < t < rest_to - 0.001]


def test_a_posting_on_a_data_centre_resting_long_is_not_read(clock):
    from job_apply import recommend

    calls: list[str] = []

    async def reader(url):
        calls.append(url)
        raise RuntimeError("no posting")

    async def body():
        search_module.rest_workday(WD1_B, 60.0)
        return await recommend._read({"url": WD1_A}, [(reader, WD1_A)], asyncio.Semaphore(1))

    assert asyncio.run(body()) is None and calls == [] and clock.sleeps == []


def test_a_posting_read_refused_rests_its_data_centre_and_keeps_its_slot(clock):
    from job_apply import recommend
    from job_apply.postings import FetchError

    held: list[bool] = []
    slot = asyncio.Semaphore(1)

    async def reader(url):
        held.append(slot.locked())
        raise FetchError(f"HTTP 429 from {url}")

    async def body():
        return await recommend._read({"url": WD1_A}, [(reader, WD1_A)], slot)

    assert asyncio.run(body()) is None
    assert held == [True]  # (one of the six reads at once, as it was before)
    assert search_module._RESTS["wd1.myworkdayjobs.com"] == pytest.approx(search_module.WORKDAY_REST)


def test_a_taleo_career_section_that_says_it_is_unavailable_is_the_sites_trouble_not_no_openings():
    """Kforce's career section, Dec 19: HTTP 200 with careerSectionUnAvailable and no list. That's the board closed
    for now, said as the search's error, never "nothing found"."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"requisitionList": None, "facetResults": None, "pagingData": None,
                                         "queryString": None, "careerSectionUnAvailable": True,
                                         "supportedLanguages": None})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("recruiter", location="AZ", client=client, companies=[
                {"name": "K Co", "search": {"taleo": {"host": "myhiring.kco.com", "section": "ex", "portal": "101"}}}])
    out = asyncio.run(go())
    assert not out["results"]
    assert out["errors"] == {"K Co": "SearchError: myhiring.kco.com says its job board is unavailable right now"}, out


DEAD = ("careers-a", "careers-b", "careers-c")


def _dead_and_alive(live: tuple[str, ...] = ("Greenhouse Co",)):
    """Three Workday employers, a Greenhouse one, and a transport where only `live`'s sites answer."""
    companies = [{"name": f"Workday {x}", "search": {"workday": f"https://{x}.wd1.myworkdayjobs.com/External"}}
                 for x in DEAD]
    companies.insert(0, COMPANIES[1])
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        asked.append(host)
        if host == "boards-api.greenhouse.io" and "Greenhouse Co" in live:
            return httpx.Response(200, json={"jobs": []})
        if host.startswith("careers-a") and "Workday careers-a" in live:
            return httpx.Response(500)
        raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)

    return companies, asked, handler


def _ask(monkeypatch, companies, handler, **kw):
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    monkeypatch.setattr(search_module, "EMPLOYERS_AT_ONCE", 1)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_companies("field service", location=None, client=client, companies=companies, **kw)

    return asyncio.run(go())


def test_a_job_system_that_isnt_answering_is_said_once_and_asked_no_more(monkeypatch):
    """iCIMS was offline from Dec 17: every employer on it was listed with the browser's raw net::ERR_... words. Once
    two of a system's employers have had no answer while something else answered, the rest aren't asked, and it's
    said once: which system, how many of the person's employers, and that there's nothing to do."""
    companies, asked, handler = _dead_and_alive()
    out = _ask(monkeypatch, companies, handler)
    assert out["errors"] == {"Workday": "Workday, the job system 3 of "
                                        "the employers in this search use, isn't answering. Nothing to "
                                        "do: the desk looks again at each search."}, out["errors"]
    assert {h.split(".")[0] for h in asked} == {"boards-api", "careers-a", "careers-b"}, asked  # (never the third)


def test_one_site_that_didnt_answer_is_named_and_a_site_that_answered_badly_is_no_such_thing(monkeypatch):
    companies, asked, handler = _dead_and_alive(live=("Greenhouse Co", "Workday careers-a"))
    out = _ask(monkeypatch, companies[:3], handler)  # (careers-a answers HTTP 500, careers-b nothing)
    assert out["errors"]["Workday careers-b"] == ("careers-b.wd1.myworkdayjobs.com didn't answer. The desk looks again "
                                                  "at the next search."), out["errors"]
    assert out["errors"]["Workday careers-a"].startswith("SearchError: HTTP 500"), out["errors"]


def test_where_no_employers_site_answers_its_the_persons_own_connection(monkeypatch):
    companies, asked, handler = _dead_and_alive(live=())
    out = _ask(monkeypatch, companies, handler)
    assert out["errors"] == {"Your connection": "Your computer couldn't reach any employer's site. Check your internet "
                                                "connection, then press Find jobs again."}, out["errors"]
    assert len({h.split(".")[0] for h in asked}) == 4, asked  # (nothing answered: none given up on)
    out = _ask(monkeypatch, companies[1:], handler)  # (one system alone: it can't be told from the person's own)
    assert all("didn't answer" in e for e in out["errors"].values()) and len(out["errors"]) == 3, out["errors"]


def test_a_browser_searchs_unanswered_sites_are_said_in_plain_words(srv, monkeypatch):
    """iCIMS searches go through the browser, whose failure is "net::ERR_NAME_NOT_RESOLVED at ...": the same words as
    any other, and the third of a system that isn't answering isn't opened."""
    from playwright.async_api import Error as PlaywrightError

    companies = [COMPANIES[1]] + [{"name": f"iCIMS {x}", "search": {"icims": x}} for x in DEAD]
    monkeypatch.setattr(srv, "load_companies", lambda: companies)
    monkeypatch.setattr(search_module, "_plain_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"jobs": []}))))
    opened: list[str] = []

    async def down(url, inner=None):
        opened.append(url)
        raise PlaywrightError(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {url}")

    monkeypatch.setattr(srv.browser, "frames_html", down)
    out = asyncio.run(srv.search_company_jobs("field service | customer engineer", location="AZ"))
    assert out["errors"] == {"iCIMS": "iCIMS, the job system 3 of "
                                      "the employers in this search use, isn't answering. Nothing to do: "
                                      "the desk looks again at each search."}, out["errors"]
    assert len(opened) == 2 and "careers-c.icims.com" not in "".join(opened), opened  # (one wording each, two of three)
    monkeypatch.setattr(srv, "load_companies", lambda: companies[:2])
    out = asyncio.run(srv.search_company_jobs("field service", location="AZ"))
    assert out["errors"] == {"iCIMS careers-a": "careers-a.icims.com didn't answer. The desk looks again at the next "
                                                "search."}, out["errors"]


def _wd(name, centre="wd1"):
    return {"name": name, "search": {"workday": f"https://{name.lower()}.{centre}.myworkdayjobs.com/External"}}


def _answers(asked, slow=0.0):
    """A transport where "dead..." hosts don't resolve, "slow..." ones answer late, and any other answers."""
    async def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.host.split(".")[0]
        asked.append(name)
        if name.startswith("dead") or name == "careers":
            raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)
        if name.startswith("slow"):
            await asyncio.sleep(slow)
        if "greenhouse" in request.url.host:
            return httpx.Response(200, json={"jobs": []})
        return httpx.Response(200, json={"total": 1, "jobPostings": [
            {"title": "Technician", "externalPath": f"/job/Phoenix-AZ/T_{name}", "locationsText": "Phoenix, AZ"}]})
    return handler


def _search(monkeypatch, companies, handler, at_once=1, **kw):
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    monkeypatch.setattr(search_module, "EMPLOYERS_AT_ONCE", at_once)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_companies("technician", location=kw.get("location"), client=client,
                                          companies=companies)

    return asyncio.run(go())


def test_an_employer_given_up_on_is_asked_after_all_once_its_server_answers(monkeypatch):
    """Eight are searched at once: two dead tenants of a data centre had the next one skipped while another of the same
    data centre was still reading, and then nothing said it was never asked (the review of the stops package)."""
    asked: list[str] = []
    companies = [COMPANIES[1], _wd("DeadA"), _wd("DeadB"), _wd("Slow"), _wd("Last")]
    out = _search(monkeypatch, companies, _answers(asked, slow=0.5), at_once=3)
    assert "last" in asked, asked
    assert {r["company"] for r in out["results"]} == {"Slow", "Last"}, out
    assert set(out["errors"]) == {"DeadA", "DeadB"}, out["errors"]


def test_an_employer_never_asked_is_listed_as_not_searched(monkeypatch):
    asked: list[str] = []
    companies = [COMPANIES[1], _wd("DeadA"), _wd("DeadB"), _wd("Third"), _wd("Works", "wd12")]

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host.split(".")[0] == "third":
            raise AssertionError("never asked")
        return await _answers(asked)(request)

    out = _search(monkeypatch, companies, handler)
    assert set(out["errors"]) == {"DeadA", "DeadB", "Third"}, out["errors"]
    assert "didn't ask this site" in out["errors"]["Third"] and "desk looks again" in out["errors"]["Third"]


def test_dead_tenants_of_one_data_centre_never_hide_an_employer_on_another(monkeypatch):
    asked: list[str] = []
    out = _search(monkeypatch, [COMPANIES[1], _wd("DeadA"), _wd("DeadB"), _wd("Works", "wd12")], _answers(asked))
    assert "works" in asked and [r["company"] for r in out["results"]] == ["Works"], (asked, out)
    assert set(out["errors"]) == {"DeadA", "DeadB"}, out["errors"]


def test_employers_on_domains_of_their_own_are_each_asked_and_named(monkeypatch):
    """Phenom's employers are each on their own domain: two dead ones say nothing of the rest."""
    asked: list[str] = []

    def phenom(name, host):
        return {"name": name, "search": {"phenom": f"https://{host}/us/en"}}

    async def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if request.url.host.startswith("careers.dead"):
            raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)
        if "greenhouse" in request.url.host:
            return httpx.Response(200, json={"jobs": []})
        return httpx.Response(500)

    companies = [COMPANIES[1], phenom("A", "careers.deada.example"), phenom("B", "careers.deadb.example"),
                 phenom("C", "careers.works.example")]
    out = _search(monkeypatch, companies, handler)
    assert "careers.works.example" in asked and "Phenom" not in out["errors"], (asked, out["errors"])
    assert "didn't answer" in out["errors"]["A"] and "didn't answer" in out["errors"]["B"], out["errors"]


def test_offline_is_the_connection_whatever_was_kept_or_resting(monkeypatch, job_apply_home):
    """An hourly employer's kept answer and a resting Workday data centre's made-up 429 are no site answering."""
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT", raising=False)
    monkeypatch.setattr(search_module, "by_place", lambda c, k, t, near=False: c["name"] == "Hourly")
    hourly = {"name": "Hourly", "search": {"phenom": "https://careers.hourly.example/us/en"}}
    terms = search_module.location_terms("Phoenix, AZ")
    search_module._Keep(False).put(
        search_module._Keep.key("phenom", hourly["search"]["phenom"], terms),
        [search_module.Listing("Hourly", "Technician", "https://careers.hourly.example/job/1", "Phoenix, AZ")])
    search_module.rest_workday("https://resting.wd5.myworkdayjobs.com/x", 600)

    def down(request):
        raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)

    def oracle(n):
        return {"name": n, "search": {"oracle": {"host": f"{n}.fa.us2.oraclecloud.com", "site": "CX"}}}

    out = _search(monkeypatch, [hourly, COMPANIES[1], oracle("o1"), oracle("o2"), _wd("Resting", "wd5")], down,
                  location="Phoenix, AZ")
    assert set(out["errors"]) == {"Your connection", "Resting"}, out["errors"]
    assert [r["company"] for r in out["results"]] == ["Hourly"], out["results"]


def test_a_browser_that_wont_start_is_no_site_answering(srv, monkeypatch):
    from playwright.async_api import Error as PlaywrightError

    companies = [{"name": "IC", "search": {"icims": "careers-x"}}] + [
        {"name": n, "search": {"oracle": {"host": f"{n}.fa.us2.oraclecloud.com", "site": "CX"}}} for n in ("o1", "o2")]

    def down(request):
        raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)

    async def nobrowser(url, inner=None):
        raise PlaywrightError("BrowserType.launch: Executable doesn't exist at /x/chrome")

    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    monkeypatch.setattr(srv, "load_companies", lambda: companies)
    monkeypatch.setattr(search_module, "_plain_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(down)))
    monkeypatch.setattr(srv.browser, "frames_html", nobrowser)
    out = asyncio.run(srv.search_company_jobs("technician", location="AZ"))
    assert set(out["errors"]) == {"Your connection", "IC"}, out["errors"]


def test_a_connection_that_fails_is_tried_twice_and_waited_on_for_five_seconds(monkeypatch):
    """A dead site held one of the search's places for three tries of 20 s each."""
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    asked = []

    def dead(request: httpx.Request) -> httpx.Response:
        asked.append(1)
        raise httpx.ConnectError("unreachable")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(dead)) as client:
            return await search_companies("field service", client=client, location=None,
                                          companies=[{"name": "Dead", "search": {"greenhouse": "dead"}}])
    out = asyncio.run(go())
    assert len(asked) == 2 and "didn't answer" in out["errors"]["Dead"]
    for client in (search_module._plain_client(), postings.reading_client()):
        assert (client.timeout.connect, client.timeout.read) == (5.0, 20.0)
        asyncio.run(client.aclose())


def test_a_workday_posting_that_answers_429_is_not_asked_again_and_its_data_centre_rests():
    """Its page is on the data centre that just refused: the second request is one more refusal."""
    asked = []

    def refusing(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(429, headers={"Retry-After": "90"})

    url = "https://wdco.wd1.myworkdayjobs.com/External/job/Phoenix-AZ/Technician_R1"

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(refusing)) as client:
            await postings.fetch_posting(url, client=client)
    with pytest.raises(postings.FetchError):
        asyncio.run(go())
    assert len(asked) == 1 and "/wday/cxs/" in asked[0]
    assert 60 < search_module.resting_long(url) <= 90


def test_another_systems_refused_posting_still_falls_back_to_its_page():
    asked = []

    def refusing(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(429)
        return httpx.Response(200, text="<html><head><title>Technician</title></head><body>x</body></html>")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(refusing)) as client:
            return await postings.fetch_posting("https://job-boards.greenhouse.io/acme/jobs/5", client=client)
    asyncio.run(go())
    assert asked == ["boards-api.greenhouse.io", "job-boards.greenhouse.io"]


# ------------------------------------------------- asking a site for less

def workday_of(asked: list, total: int = 60, titles=("Zeta Wrangler",), where="Chandler, AZ", gone: tuple = (),
               facets=None):
    """A Workday site whose place filter counts `total` openings, 20 a page. `gone`: statuses it answers, in turn, to a
    request filtered by place (the filter's id changed)."""
    answers = list(gone)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            asked.append(("GET", request.url.path))
            return httpx.Response(200, json={"jobPostingInfo": {"location": "Chandler, AZ"}})
        body = json.loads(request.content)
        asked.append((body["searchText"], body["appliedFacets"], body["offset"]))
        if body["appliedFacets"] and answers:
            status = answers.pop(0)
            return httpx.Response(status, json={"total": 0, "jobPostings": []})
        count = max(0, min(20, total - body["offset"]))
        out = {"total": total, "jobPostings": [
            {"title": titles[(body["offset"] + i) % len(titles)], "externalPath": f"/job/X/R{body['offset'] + i}",
             "locationsText": where} for i in range(count)]}
        if not body["appliedFacets"] and body["offset"] == 0:
            out["facets"] = facets or STATE_FACETS
        return httpx.Response(200, json=out)
    return answer


def test_a_workday_site_with_few_openings_is_read_once_and_titles_matched_here(wall, unpaced):
    """Four titles cost an unfiltered and a filtered request each, and the fifth title on was never asked for. Where the
    place filter counts few, every opening is read once, for all the titles."""
    asked: list = []
    out = run_kept(workday_of(asked, total=60, titles=("Clerk", "Zeta Wrangler")), companies=(ORDINARY_WD,))
    assert [a[0] for a in asked] == [""] * 4 and len(asked) == 4  # (the facets, then three pages)
    assert "Zeta Wrangler" in {r["title"] for r in out["results"] if r["title_match"]}


def test_a_workday_place_filter_is_kept_a_week_and_looked_up_again_when_it_stops_working(wall, unpaced):
    asked: list = []
    run_kept(workday_of(asked, total=20), companies=(ORDINARY_WD,))
    asked.clear()
    run_kept(workday_of(asked, total=20), companies=(ORDINARY_WD,))
    assert [a[1] for a in asked] == [{"locations": ["loc-chandler"]}]  # (no unfiltered request to find it again)
    for status in (400, 422):
        asked.clear()
        out = run_kept(workday_of(asked, total=20, gone=(status,)), companies=(ORDINARY_WD,))
        assert [bool(a[1]) for a in asked] == [True, False, True] and out["results"] and not out["errors"]
    asked.clear()
    wall.now += search_module.FACTS_KEPT + 1
    run_kept(workday_of(asked, total=20), companies=(ORDINARY_WD,))
    assert [bool(a[1]) for a in asked] == [False, True]


def workday_titles(asked: list, here: dict[str, int], others: int = 0, other_where: str = "Chandler, AZ",
                   by_id: dict | None = None):
    """A Workday site answering honestly for each title: `here`, its openings in the state, after 200 elsewhere, and
    `others` in the state of no title. A title that finds nothing lists no places. `by_id`: {"id": the filter's id} as
    it is now; any other id finds nothing."""
    rows = [(f"{t} away {i}", "Austin, TX") for t in here for i in range(200)]
    rows += [(f"{t} {i}", "Chandler, AZ") for t, n in here.items() for i in range(n)]
    rows += [(f"Clerk {i}", other_where) for i in range(others)]
    now = by_id or {"id": "loc-az"}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            asked.append(("GET", request.url.path))
            return httpx.Response(200, json={"jobPostingInfo": {"location": "Chandler, AZ"}})
        body = json.loads(request.content)
        facets = body["appliedFacets"]
        asked.append((body["searchText"], bool(facets), body["offset"]))
        got = [r for r in rows if body["searchText"].casefold() in r[0].casefold()]
        away = len(got)
        if facets:
            got = [r for r in got if r[1] != "Austin, TX"] if facets == {"locations": [now["id"]]} else []
        out: dict = {"total": len(got), "jobPostings": [
            {"title": x, "externalPath": f"/job/X/R{rows.index((x, w))}", "locationsText": w}
            for x, w in got[body["offset"]:body["offset"] + 20]]}
        if not facets and away:
            out["facets"] = [{"facetParameter": "locations", "descriptor": "Locations", "values": [
                {"descriptor": "Arizona", "id": now["id"], "count": away}]}]
        return httpx.Response(200, json=out)
    return answer


def workday_search(asked: list, site, titles: list[str]) -> list[str]:
    asked.clear()
    out = run_kept(site, companies=(ORDINARY_WD,), query=" | ".join(titles))
    assert not out["errors"]
    return sorted(r["title"] for r in out["results"] if not r["title"].startswith("Clerk"))


NINE = [f"Beta Wrangler {i}" for i in range(9)]


def test_a_title_that_finds_nothing_never_takes_the_place_filter_from_the_others(wall, unpaced):
    """The first of two titles found nothing anywhere, so its answer listed no places, and the second was asked for
    without a place: its openings in the state were left among all the others', past what is read."""
    asked: list = []
    site = workday_titles(asked, {"Beta Wrangler": 9}, others=300)
    assert workday_search(asked, site, ["Alpha Wrangler", "Beta Wrangler"]) == NINE
    assert len(asked) <= 3
    # (the filter kept since: the title with nothing there takes nothing from the other, and nothing is looked up)
    assert workday_search(asked, site, ["Alpha Wrangler", "Beta Wrangler"]) == NINE
    assert asked == [("Alpha Wrangler", True, 0), ("Beta Wrangler", True, 0)]
    # ... nor the one asked first, by the filter kept, when it finds nothing there
    assert workday_search(asked, site, ["Gamma Wrangler", "Beta Wrangler"]) == NINE and len(asked) == 2


def test_four_titles_of_a_site_with_nothing_there_last_time_each_keep_the_place(wall, unpaced):
    """A week's "nothing in the area" asks each title by name, where the first finding nothing took the filter away."""
    asked: list = []
    four = ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler", "Delta Wrangler"]

    def elsewhere(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"total": 40, "jobPostings": [], "facets": [
            {"facetParameter": "locations", "descriptor": "Locations",
             "values": [{"descriptor": "Texas", "id": "loc-tx", "count": 40}]}]})
    workday_search(asked, elsewhere, four)
    site = workday_titles(asked, {"Beta Wrangler": 9, "Delta Wrangler": 1}, others=300)
    assert workday_search(asked, site, four) == [*NINE, "Delta Wrangler 0"]


def test_a_kept_place_filter_that_changed_is_looked_up_and_the_first_title_asked_again(wall, unpaced):
    """The first title's empty answer to a kept filter is taken as its own; where the next finds the filter changed, the
    first is asked again with the new one."""
    asked: list = []
    by_id = {"id": "loc-az"}
    site = workday_titles(asked, {"Alpha Wrangler": 2, "Beta Wrangler": 9}, by_id=by_id)
    both = ["Alpha Wrangler 0", "Alpha Wrangler 1", *NINE]
    query = ["Alpha Wrangler", "Beta Wrangler"]
    assert workday_search(asked, site, query)[:2] == both[:2]
    by_id["id"] = "loc-az-new"
    found = workday_search(asked, site, query)
    assert set(found) >= set(NINE[:8]) and {"Alpha Wrangler 0", "Alpha Wrangler 1"} <= set(found)
    assert workday_search(asked, site, query) == found and len(asked) == 2  # (the new one is kept)


@pytest.mark.parametrize("others", [0, 300], ids=["a small site", "a large site"])
@pytest.mark.parametrize("company", ["ordinary", "hourly"])
def test_a_kept_place_filter_that_changed_never_hides_a_sites_openings(wall, unpaced, others, company):
    """With three titles or more, or an hourly employer, an old filter's empty answer was believed for them all, with no
    error, until the week was over."""
    asked: list = []
    by_id = {"id": "loc-az"}
    four = ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler", "Delta Wrangler"]
    site = workday_titles(asked, {"Alpha Wrangler": 1, "Beta Wrangler": 2}, others=others, by_id=by_id)
    who = ORDINARY_WD if company == "ordinary" else HOURLY_WD

    def search() -> tuple[list[str], int]:
        asked.clear()
        out = run_kept(site, companies=(who,), query=" | ".join(four), fresh=False)
        assert not out["errors"]
        return sorted(r["title"] for r in out["results"] if not r["title"].startswith("Clerk")), len(asked)
    first = search()
    assert first[0] == ["Alpha Wrangler 0", "Beta Wrangler 0", "Beta Wrangler 1"]
    by_id["id"] = "loc-az-new"
    wall.now += 13 * 3600
    assert search()[0] == first[0]
    wall.now += 13 * 3600
    again, requests = search()
    assert again == first[0] and requests <= first[1]  # (the new one is kept)


def test_a_workday_site_with_a_middling_count_there_is_asked_by_title_not_read_whole(wall, unpaced):
    """A hundred and fifty openings in the state were read whole for four titles, eight pages and more, where asking
    for each title takes four; and the places of other work's "3 Locations" openings were read besides."""
    asked: list = []
    four = ["Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler", "Delta Wrangler"]
    site = workday_titles(asked, {}, others=150, other_where="3 Locations")
    assert workday_search(asked, site, four) == [] and len(asked) == 6
    assert workday_search(asked, site, four) == [] and len(asked) == 5  # (none found any: the filter looked at once)
    # (few enough for the titles asked: read whole, once for all of them, and no place of other work's)
    small = workday_titles(asked, {"Beta Wrangler": 2}, others=30, other_where="3 Locations")
    wall.now += search_module.FACTS_KEPT + 1
    assert workday_search(asked, small, four) == NINE[:2] and len(asked) == 3


def test_workday_places_are_read_only_for_openings_that_will_be_kept(wall, unpaced):
    asked: list = []
    out = run_kept(workday_of(asked, total=60, where="3 Locations", titles=("Alpha Wrangler",)),
                   companies=(ORDINARY_WD,), limit=5)
    assert len(out["results"]) == 5 and sum(a[0] == "GET" for a in asked) == 5


def test_a_workday_read_that_fails_part_way_is_not_asked_again_for_the_other_titles(wall, unpaced):
    asked: list = []
    inner = workday_of(asked, total=60, titles=("Alpha Wrangler",))

    def answer(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["offset"] == 40:
            asked.append("refused")
            return httpx.Response(403)
        return inner(request)
    out = run_kept(answer, companies=(ORDINARY_WD,))
    assert len(asked) == 4 and out["results"]  # (the facets, two pages, one refusal)
    assert "the site refused, so its other 3 searches weren't tried" in out["errors"]["Plain Co"]


def test_a_workday_site_that_refuses_its_second_page_is_asked_for_no_postings_place(wall, unpaced):
    asked: list = []
    inner = workday_of([], total=60, where="3 Locations", titles=("Alpha Wrangler",))

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.method)
        if request.method == "POST" and json.loads(request.content)["offset"] == 20:
            return httpx.Response(403)
        return inner(request)
    out = run_kept(answer, companies=(ORDINARY_WD,))
    assert "GET" not in asked and "HTTP 403" in out["errors"]["Plain Co"]


def test_an_employer_that_isnt_hourly_keeps_a_near_title_before_the_rest(wall, unpaced):
    """Read by place, "Equipment Engineer" was cut by newer openings, where the desk recommends it to a person looking
    for equipment technician work."""
    titles = tuple(f"Clerk {n}" for n in range(15)) + ("Equipment Engineer",)
    out = run_kept(workday_of([], total=16, titles=titles), companies=(ORDINARY_WD,), query="equipment technician",
                   limit=10)
    assert "Equipment Engineer" in [r["title"] for r in out["results"]]


ORACLE_HOME = places.Place("Phoenix", "AZ", 33.4484, -112.074)


def oracle_around(asked: list[str], says_back: bool = True, finds: int = 300):
    """A site where a title finds `finds` openings, two of them in the area, and the area has two."""
    def answer(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        asked.append(url.split("finder=", 1)[1])
        said = dict(re.findall(r"(\w+)=([^,;]*)", url.split("finder=", 1)[1]))
        if "keyword" not in said and "selectedLocationsFacet" not in said and "radius" not in said:
            return httpx.Response(200, json={"items": [{"locationsFacet": ORACLE_FACET, "requisitionList": []}]})
        item: dict = {"TotalJobsCount": 2, "requisitionList": [
            {"Id": "1", "Title": "Alpha Wrangler", "PrimaryLocation": "United States",
             "workLocation": [{"Latitude": "33.41", "Longitude": "-111.83"}]},
            {"Id": "2", "Title": "Zeta Wrangler", "PrimaryLocation": "Chandler, AZ, United States"}]}
        if "keyword" in said:
            item["TotalJobsCount"] = finds
            item["requisitionList"] += [{"Id": str(n), "Title": "Alpha Wrangler", "PrimaryLocation": "Austin, TX, US"}
                                        for n in range(3, min(finds, 200) + 1)]
        if "radius" in said and says_back:
            item.update(Latitude=float(said["latitude"]), Longitude=float(said["longitude"]),
                        Radius=float(said["radius"]))
        if "selectedLocationsFacet" in said:
            item["SelectedLocationsFacet"] = said["selectedLocationsFacet"]
        return httpx.Response(200, json={"items": [item]})
    return answer


def test_an_oracle_site_is_asked_by_distance_from_the_home_town(wall, unpaced):
    asked: list[str] = []
    out = run_kept(oracle_around(asked), companies=(ORDINARY_ORACLE,), near=ORACLE_HOME, within=25)
    # (each title once, and the area once, after the first title that finds more than one answer holds)
    assert len(asked) == 1 + 4 and "latitude=33.4484,longitude=-112.074,radius=25,radiusUnit=MI" in asked[1]
    assert "limit=200" in asked[1] and "keyword" not in asked[1]
    # (a row that names only the country is placed by its own coordinates)
    assert {r["location"] for r in out["results"]} == {"Mesa, AZ", "Chandler, AZ, United States"}


def test_an_oracle_site_that_doesnt_say_it_searched_there_is_asked_for_the_state(wall, unpaced):
    asked: list[str] = []
    run_kept(oracle_around(asked, says_back=False), companies=(ORDINARY_ORACLE,), near=ORACLE_HOME, within=25)
    assert ["radius" in a for a in asked][:4] == [False, True, False, False]
    assert "selectedLocationsFacet" in asked[3]
    asked.clear()
    run_kept(oracle_around(asked, says_back=False), companies=(ORDINARY_ORACLE,), near=ORACLE_HOME, within=25)
    assert not any("radius" in a for a in asked)  # (remembered)


def oracle_no_state(asked: list[str], near_home: int, says_back: bool = True, radius: int | str = 200,
                    where: str = "Mesa, AZ, United States", posted: str = ""):
    """An hourly site with no value for the state: `near_home` openings around the town, and each title finds one in a
    far town of the state among those of the whole country."""
    def answer(request: httpx.Request) -> httpx.Response:
        said = dict(re.findall(r"(\w+)=([^,;]*)", unquote(str(request.url)).split("finder=", 1)[1]))
        asked.append("title" if said.get("keyword") else "radius" if "radius" in said else "places")
        item: dict = {"requisitionList": [], "locationsFacet": [{"Id": 1, "Name": "Austin, TX, United States"}]}
        if "radius" in said:
            if radius in ("slow", "cut"):
                raise (httpx.ReadTimeout if radius == "slow" else httpx.RemoteProtocolError)("no", request=request)
            if radius != 200:
                return httpx.Response(int(radius))
            item.update(TotalJobsCount=near_home, requisitionList=[
                {"Id": str(n), "Title": "Alpha Wrangler", "PrimaryLocation": where, "PostedDate": posted}
                for n in range(int(said.get("offset", 0)), near_home)][:200])
            if says_back:
                item.update(Latitude=float(said["latitude"]), Longitude=float(said["longitude"]),
                            Radius=float(said["radius"]))
        elif said.get("keyword"):
            item.update(TotalJobsCount=1, requisitionList=[
                {"Id": "9001", "Title": "Alpha Wrangler", "PrimaryLocation": "Yuma, AZ, United States"}])
        return httpx.Response(200, json={"items": [item]})
    return answer


def test_an_hourly_oracle_site_without_the_state_is_asked_around_the_home_town(wall, unpaced):
    """Dollar General's (live Dec 26): no value for Arizona, 27,000 openings for a title, none of the first 200 there,
    so nothing was listed for a person who set no "Within N miles"."""
    asked: list[str] = []
    out = run_kept(oracle_no_state(asked, 60), companies=(HOURLY_ORACLE,), near=ORACLE_HOME, limit=40)
    assert asked == ["places", "radius"] and len(out["results"]) == 40  # (as many near home as are kept: enough)


@pytest.mark.parametrize("near_home, says_back, radius", [(5, True, 200), (60, False, 200), (5, True, 400),
                                                          (5, True, 500), (5, True, "slow"), (5, True, "cut")])
def test_an_hourly_oracle_sites_farther_openings_are_never_left_out_for_the_near_ones(wall, unpaced, near_home,
                                                                                      says_back, radius):
    """With no distance set, what lies past the home town's 100 miles is listed too, where fewer are near than are
    kept; and a site that can't be asked so, however it says that, is asked by title as ever."""
    asked: list[str] = []
    out = run_kept(oracle_no_state(asked, near_home, says_back, radius), companies=(HOURLY_ORACLE,), near=ORACLE_HOME,
                   limit=40)
    where = [r["location"].split(",")[0] for r in out["results"]]
    assert "Yuma" in where and where.count("Mesa") == (5 if near_home == 5 and radius == 200 else 0)
    assert not out["errors"]


@pytest.mark.parametrize("near, kw", [({"where": "Laughlin, NV, United States"}, {}),
                                      ({"posted": "2020-01-02"}, {"posted_within_days": 14})])
def test_near_openings_that_wont_be_listed_are_never_counted_as_enough(wall, unpaced, near, kw):
    """A Kingman home has Nevada's openings within its 100 miles: forty of them, none of the state searched, ended the
    search with nothing listed; so did forty posted too long ago."""
    asked: list[str] = []
    out = run_kept(oracle_no_state(asked, 60, **near), companies=(HOURLY_ORACLE,), near=ORACLE_HOME, limit=40, **kw)
    assert "title" in asked and [r["location"] for r in out["results"]] == ["Yuma, AZ, United States"]


@pytest.mark.parametrize("home, near_home, listed", [
    (ORACLE_HOME, 60, {"Mesa, AZ, United States"}),
    (ORACLE_HOME, 5000, {"Mesa, AZ, United States"}),  # (too many near home too: the newest there)
    (None, 60, {"Yuma, AZ, United States"}),  # (no home town: the newest of the state)
])
def test_an_hourly_oracle_site_with_too_many_in_the_state_lists_as_many_as_are_kept(wall, unpaced, home, near_home,
                                                                                   listed):
    """More than is read by place in the whole state: only what each title's first 200 in the country had was listed,
    a few, with nothing said."""
    asked: list[str] = []
    inner = oracle_no_state(asked, near_home)

    def answer(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        if "selectedLocationsFacet" in url:
            asked.append("state")
            return httpx.Response(200, json={"items": [{"TotalJobsCount": 5000, "SelectedLocationsFacet": ORACLE_AZ_ID,
                                                        "requisitionList": [
                {"Id": f"s{len(asked)}-{n}", "Title": "Alpha Wrangler", "PrimaryLocation": "Yuma, AZ, United States"}
                for n in range(200)]}]})
        if "keyword" not in url and "radius" not in url:
            asked.append("places")
            return httpx.Response(200, json={"items": [{"locationsFacet": ORACLE_FACET, "requisitionList": []}]})
        return inner(request)
    out = run_kept(answer, companies=(HOURLY_ORACLE,), query="Alpha Wrangler", near=home, limit=40)
    assert asked == ["places", "state", "state", *["radius"] * (0 if home is None else 1 if near_home == 60 else 2)]
    assert {r["location"] for r in out["results"]} == listed and len(out["results"]) == 40 and not out["errors"]


def test_a_title_none_of_the_newest_near_home_has_is_still_asked_for(wall, unpaced):
    """Forty of one title among the newest near home were enough, and the other title's older openings weren't looked
    for, with nothing said."""
    asked: list[str] = []
    inner = oracle_no_state(asked, 5000)

    def answer(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        if "keyword" in url:
            asked.append(re.search(r'keyword="([^"]*)"', url).group(1))  # type: ignore[union-attr]
            return httpx.Response(200, json={"items": [{"TotalJobsCount": 10, "requisitionList": [
                {"Id": f"b{n}", "Title": "Beta Wrangler", "PrimaryLocation": "Phoenix, AZ, United States"}
                for n in range(10)]}]})
        return inner(request)
    out = run_kept(answer, companies=(HOURLY_ORACLE,), query="Beta Wrangler | Alpha Wrangler", near=ORACLE_HOME,
                   limit=40)
    assert asked == ["places", "radius", "radius", "Beta Wrangler"] and not out["errors"]
    titles = [r["title"] for r in out["results"]]
    assert titles.count("Beta Wrangler") == 10 and titles.count("Alpha Wrangler") == 30


def test_an_ordinary_oracle_site_with_too_many_near_one_town_is_asked_near_another(wall, unpaced):
    """"Too many there" was remembered for a week without the town: after a move the new town wasn't looked at."""
    asked: list[str] = []
    inner = oracle_no_state([], 5000)

    def answer(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        asked.append("radius" if "radius" in url else "title")
        if "radius" in url:
            return inner(request)
        return httpx.Response(200, json={"items": [{"TotalJobsCount": 900, "requisitionList": [
            {"Id": f"{len(asked)}-{n}", "Title": "Alpha Wrangler", "PrimaryLocation": "Austin, TX, United States"}
            for n in range(200)]}]})
    tucson = places.Place("Tucson", "AZ", 32.2226, -110.9747)
    for home, reads in ((ORACLE_HOME, True), (ORACLE_HOME, False), (tucson, True)):
        asked.clear()
        run_kept(answer, companies=(ORDINARY_ORACLE,), near=home, within=25)
        assert ("radius" in asked) is reads


def test_what_a_workday_read_gave_before_it_failed_is_listed_however_it_names_places(wall, unpaced):
    inner = workday_of([], total=60, where="Store 1234", titles=("Alpha Wrangler",))

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and json.loads(request.content)["offset"] == 20:
            return httpx.Response(500)
        return inner(request)
    out = run_kept(answer)
    assert len(out["results"]) == 20 and "are listed" in out["errors"][HOURLY_WD["name"]]


def test_a_refusal_on_the_second_page_near_home_keeps_the_first(wall, unpaced):
    asked: list[str] = []
    inner = oracle_no_state(asked, 300)

    def answer(request: httpx.Request) -> httpx.Response:
        if "offset=200," in unquote(str(request.url)):
            asked.append("refused")
            return httpx.Response(403)
        return inner(request)
    out = run_kept(answer, companies=(HOURLY_ORACLE,), near=ORACLE_HOME, limit=40)
    assert asked == ["places", "radius", "refused"] and len(out["results"]) == 40
    assert "HTTP 403" in out["errors"][HOURLY_ORACLE["name"]]


def test_an_hourly_oracle_sites_refusal_around_the_home_town_ends_its_search(wall, unpaced):
    asked: list[str] = []
    out = run_kept(oracle_no_state(asked, 5, radius=403), companies=(HOURLY_ORACLE,), near=ORACLE_HOME)
    assert asked == ["places", "radius"] and "HTTP 403" in out["errors"][HOURLY_ORACLE["name"]]


def test_any_distance_is_never_answered_with_the_openings_kept_for_a_distance(wall, unpaced):
    """"Within 100 miles", then "Any distance" and Find jobs again: the kept 100-mile answer was given for 6 hours."""
    asked: list[str] = []
    run_kept(oracle_around(asked), companies=(HOURLY_ORACLE,), near=ORACLE_HOME, within=100)
    asked.clear()
    run_kept(oracle_around(asked), companies=(HOURLY_ORACLE,), near=ORACLE_HOME)
    assert any("selectedLocationsFacet" in a for a in asked)


def test_an_oracle_site_is_asked_around_the_home_town_only_where_the_state_isnt_there(wall, unpaced):
    asked: list[str] = []
    run_kept(oracle_around(asked), companies=(HOURLY_ORACLE,), near=ORACLE_HOME, fresh=True)
    assert "selectedLocationsFacet" in asked[1] and not any("radius" in a for a in asked)
    # never an employer that isn't hourly, nor a home town outside the place searched
    for company, home in ((ORDINARY_ORACLE, ORACLE_HOME), (HOURLY_ORACLE, places.Place("Austin", "TX", 30.27, -97.74))):
        asked.clear()
        run_kept(oracle_no_state(asked, 60), companies=(company,), near=home, fresh=True)
        assert "title" in asked and "radius" not in asked


def eightfold_site(asked: list, filter_works: bool = True, finds: int = 60):
    """An Eightfold site: one opening in the state by its filter; each title finds `finds`, wherever they are."""
    def answer(request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        asked.append((query["query"], query["location"], int(query["start"])))
        placed = bool(query["location"])
        where = "Phoenix, AZ" if placed or query["start"] == "0" else "Austin, TX"
        count = (1 if filter_works else 0) if placed else finds
        rows = [{"name": "Alpha Wrangler", "id": int(query["start"]) + i, "locations": [where]}
                for i in range(min(10, max(0, count - int(query["start"]))))]
        return httpx.Response(200, json={"data": {"count": count, "positions": rows}})
    return answer


EIGHTFOLD = {"name": "Eight Co", "search": {"eightfold": {"host": "careers.example.com", "domain": "example.com"}}}


def test_an_eightfold_site_is_sent_the_state_and_scanned_only_for_the_first_title_when_that_finds_nothing(wall,
                                                                                                      unpaced):
    asked: list = []
    run_kept(eightfold_site(asked), companies=(EIGHTFOLD,), query="Alpha Wrangler | Beta Wrangler")
    # (once a week, each title's own pages, for those that name no state)
    assert asked == [(t, "", n) for t in ("Alpha Wrangler", "Beta Wrangler") for n in range(0, 60, 10)]
    asked.clear()
    run_kept(eightfold_site(asked), companies=(EIGHTFOLD,), query="Alpha Wrangler | Beta Wrangler")
    # (none did: each title's first page wherever its openings are, then sent the state)
    assert asked == [("Alpha Wrangler", "", 0), ("Alpha Wrangler", "Arizona, United States", 0),
                     ("Beta Wrangler", "", 0), ("Beta Wrangler", "Arizona, United States", 0)]
    asked.clear()
    run_kept(eightfold_site(asked, finds=50), companies=(EIGHTFOLD,), query="Alpha Wrangler")
    assert asked == [("Alpha Wrangler", "", n) for n in range(0, 50, 10)]  # (few enough: read whole, as ever)
    asked.clear()
    run_kept(eightfold_site(asked, filter_works=False), companies=(EIGHTFOLD,),
             query="Alpha Wrangler | Beta Wrangler")
    # (the state's request takes the place of the last of the 20 pages a title's openings are read to)
    assert [a for a in asked if a[1]] == [("Alpha Wrangler", "Arizona, United States", 0)]
    assert [a for a in asked if not a[1]] == [*(("Alpha Wrangler", "", n) for n in range(0, 60, 10)),
                                              ("Beta Wrangler", "", 0)]
    asked.clear()
    run_kept(eightfold_site(asked, filter_works=False), companies=(EIGHTFOLD,), query="Alpha Wrangler")
    assert not any(a[1] for a in asked)  # (that the filter doesn't work is remembered)


def test_a_phenom_site_is_asked_for_a_hundred_at_once():
    assert search_module.PHENOM_PAGE == 100


def test_the_titles_asked_for_are_spread_over_the_kinds_of_work():
    """The starter titles are written kind by kind, so the first four were all a shop's."""
    asked = alternatives(" | ".join(search_module.STARTER_TITLES))
    kinds = {k["id"]: {t.casefold() for t in k["titles"]} for k in config.job_kinds()}
    assert len(asked) == 4 and not any(all(t.casefold() in of for t in asked) for of in kinds.values())
    assert alternatives("A One | B Two | C Three | D Four | Cashier") == ["A One", "B Two", "C Three", "D Four"]


def test_starbucks_is_asked_for_barista(wall, unpaced):
    asked: list = []
    starbucks = {"name": "Starbucks", "search": {"eightfold": {"host": "starbucks.eightfold.ai",
                                                               "domain": "starbucks.com"}}}
    run_kept(eightfold_site(asked), companies=(starbucks,), query=" | ".join(search_module.STARTER_TITLES))
    assert asked[0][0] == "Barista"


def test_a_workday_data_centre_is_sent_four_requests_at_once_at_most():
    """A first 429 catches every request already sent, so few are sent at once to one data centre, whichever employers
    they are for; another data centre and any other site aren't held."""
    from job_apply import search as search_module

    flying: dict[str, int] = collections.defaultdict(int)
    most: dict[str, int] = collections.defaultdict(int)

    async def answer(request: httpx.Request) -> httpx.Response:
        key = search_module.workday_centre(request.url.host) or request.url.host
        flying[key] += 1
        most[key] = max(most[key], flying[key])
        await asyncio.sleep(0.02)
        flying[key] -= 1
        return httpx.Response(200, json={})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            urls = [f"https://t{n}.wd1.myworkdayjobs.com/x" for n in range(12)]
            urls += [f"https://t{n}.wd5.myworkdayjobs.com/x" for n in range(3)] + ["https://jobs.example.com/x"] * 8
            await asyncio.gather(*(search_module._send(client, "GET", u) for u in urls))

    asyncio.run(run())
    assert most == {"wd1.myworkdayjobs.com": 4, "wd5.myworkdayjobs.com": 3, "jobs.example.com": 8}


def eight_answer(rows: list[tuple[str, str]], asked: list, fails: Callable[[dict], int] = lambda q: 0):
    """An Eightfold site answering honestly from `rows` (title, place), 10 a page; `fails`: a status for a request."""
    def answer(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        asked.append((q["query"], q["location"], int(q["start"])))
        if status := fails(q):
            return httpx.Response(status)
        got = [r for r in rows if (not q["location"] or r[1].endswith(", AZ")) and q["query"].casefold()
               in r[0].casefold()]
        return httpx.Response(200, json={"data": {"count": len(got), "positions": [
            {"name": t, "id": rows.index((t, w)), "locations": [w]}
            for t, w in got[int(q["start"]):int(q["start"]) + 10]]}})
    return answer


def oracle_catalogue(rows: list[tuple[str, str]], asked: list):
    """An Oracle site answering honestly from `rows` (title, place), as many a page as it is asked for."""
    def answer(request: httpx.Request) -> httpx.Response:
        said = dict(re.findall(r"(\w+)=([^,;]*)", unquote(str(request.url).split("finder=", 1)[1])))
        asked.append(said)
        placed = "selectedLocationsFacet" in said
        got = [x for x in rows if said.get("keyword", "").strip('"') in x[0]
               and (not placed or x[1].endswith(", AZ"))]
        start = int(said.get("offset", 0))
        return httpx.Response(200, json={"items": [{
            "TotalJobsCount": len(got), "SelectedLocationsFacet": said.get("selectedLocationsFacet", ""),
            "locationsFacet": [{"Id": "7", "Name": "AZ, United States"}],
            "requisitionList": [{"Id": t, "Title": t, "PrimaryLocation": w}
                                for t, w in got[start:start + int(said["limit"])]]}]})
    return answer


@pytest.mark.parametrize("remote, later", [({3, 12, 115}, 13), ({40}, 13), (set(), 2)])
def test_an_eightfold_titles_remote_openings_are_all_found_in_no_more_requests_than_before(wall, unpaced, remote,
                                                                                          later):
    """The state's answer holds no "Remote, United States", so a title's 121 openings are read, as they always were
    (13 requests); only where a read of them this week showed that each names its state is the state asked instead."""
    rows = [(f"Alpha Wrangler {i}", "Remote, United States" if i in remote else "Austin, TX")
            for i in range(120)] + [("Alpha Wrangler AZ", "Phoenix, AZ")]
    asked: list = []
    for cost in (13, later):
        asked.clear()
        out = run_kept(eight_answer(rows, asked), companies=(EIGHTFOLD,), query="Alpha Wrangler", limit=100)
        assert len(asked) == cost
        assert {r["title"] for r in out["results"]} == {"Alpha Wrangler AZ", *(f"Alpha Wrangler {i}" for i in remote)}
    rows.insert(0, ("Alpha Wrangler New", "Remote, United States"))  # (one put up since, on the first page)
    asked.clear()
    out = run_kept(eight_answer(rows, asked), companies=(EIGHTFOLD,), query="Alpha Wrangler", limit=100)
    assert "Alpha Wrangler New" in {r["title"] for r in out["results"]} and len(asked) == 13


@pytest.mark.parametrize("kind", ["oracle", "eightfold"])
def test_a_site_is_never_asked_more_than_before_nor_an_opening_missed_that_was_found(job_apply_home, wall, unpaced,
                                                                                     kind):
    """Made-up sites of many sizes, asked as before the search was made faster (each title's first 200 openings, a page
    at a time) and as now, twice in a week. Of a title with more than 200 openings on Eightfold, those that name no
    state may be past the pages left after the state's: the one kind of opening a search then found and now may not."""
    import random

    words = [f"{w} Wrangler" for w in ("Alpha", "Beta", "Gamma", "Delta")]
    for seed in range(40):
        for kept in job_apply_home.glob("site_facts*"):
            kept.unlink()
        r = random.Random(seed)
        titles, each = words[:r.choice([1, 4])], r.choice([3, 12, 45, 80, 150, 260])
        here, remote = r.choice([0, .02, .1, .4]), r.choice([0, .02, .1])
        rows = [(f"{t} {i}", r.choice(["Phoenix, AZ", "Mesa, AZ"]) if (x := r.random()) < here else
                 "Remote, United States" if x < here + remote else "Austin, TX") for t in words for i in range(each)]
        r.shuffle(rows)
        asked: list = []

        answer = (oracle_catalogue if kind == "oracle" else eight_answer)(rows, asked)
        before, cost = set(), 0
        for t in titles:
            read = [x for x in rows if t in x[0]][:200]
            before |= {x for x in read if not x[1].endswith("TX")}
            cost += -(-len(read) // (25 if kind == "oracle" else 10))
        for _ in range(2):
            asked.clear()
            with patch.object(search_module, "kept_limit", lambda company, limit: 5000):
                out = run_kept(answer, companies=(ORDINARY_ORACLE if kind == "oracle" else EIGHTFOLD,),
                               query=" | ".join(titles), limit=10)
            missed = before - {(x["title"], x["location"]) for x in out["results"]}
            if kind == "eightfold" and each > 200:
                missed = {x for x in missed if x[1].endswith("AZ")}
            assert len(asked) <= cost and not missed, (seed, len(asked), cost, missed)


@pytest.mark.parametrize("status", [500, 403])
@pytest.mark.parametrize("which", ["unfiltered", "state"])
def test_what_an_eightfold_site_gave_is_kept_when_its_next_request_fails(wall, unpaced, which, status):
    """The title's lookup without the place answered 500 and the state's openings, in hand, were dropped with it."""
    rows = [("Alpha Wrangler AZ", "Phoenix, AZ"), ("Alpha Wrangler R", "Remote, United States"),
            *((f"Alpha Wrangler {i}", "Austin, TX") for i in range(80))]
    asked: list = []
    run_kept(eight_answer(rows, asked), companies=(EIGHTFOLD,), query="Alpha Wrangler")  # (its remote one is read for)
    rows[:] = [r for r in rows if "Remote" not in r[1]]
    run_kept(eight_answer(rows, asked), companies=(EIGHTFOLD,), query="Alpha Wrangler")  # (each names its state now)
    asked.clear()
    out = run_kept(eight_answer(rows, asked, lambda q: status if bool(q["location"]) == (which == "state") else 0),
                   companies=(EIGHTFOLD,), query="Alpha Wrangler")
    assert f"HTTP {status}" in out["errors"]["Eight Co"]
    kept = [r["title"] for r in out["results"]]
    if which == "state":
        assert kept == ["Alpha Wrangler AZ"]
        assert "the results it gave by then are listed" in out["errors"]["Eight Co"]
    else:  # (a refusal ends the employer's search; a failure doesn't keep the state's openings from being asked for)
        assert kept == (["Alpha Wrangler AZ"] if status == 500 else [])
        assert [a for a in asked if a[1]] == ([("Alpha Wrangler", "Arizona, United States", 0)] if status == 500
                                              else [])


def test_an_eightfold_state_with_no_openings_is_believed_once_a_title_read_without_it_showed_none(wall, unpaced):
    rows = [(f"Alpha Wrangler {i}", "Austin, TX") for i in range(120)]
    asked: list = []
    run_kept(eight_answer(rows, asked), companies=(EIGHTFOLD,), query="Alpha Wrangler")
    assert len(asked) == 12 and not any(a[1] for a in asked)  # (its pages, all of them)
    asked.clear()
    rows.append(("Alpha Wrangler AZ", "Phoenix, AZ"))
    out = run_kept(eight_answer(rows, asked), companies=(EIGHTFOLD,), query="Alpha Wrangler")
    assert len(asked) == 2 and [r["title"] for r in out["results"]] == ["Alpha Wrangler AZ"]  # (asked all the same)


@pytest.mark.parametrize("status", [500, 403])
def test_what_an_oracle_title_gave_is_kept_when_the_read_by_place_fails(wall, unpaced, status):
    asked: list[str] = []
    inner = oracle_around(asked)

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status) if "radius" in str(request.url) else inner(request)

    out = run_kept(answer, companies=(ORDINARY_ORACLE,), query="Alpha Wrangler", near=ORACLE_HOME, within=25)
    assert f"HTTP {status}" in out["errors"]["Plain Oracle Co"] and "Alpha Wrangler" in [
        r["title"] for r in out["results"]]


def test_a_workday_site_with_nothing_in_the_area_costs_one_request_more_once_a_week(wall, unpaced):
    """Four titles began with a lookup under none, for a filter that isn't there: one request more, every search."""
    jobs = [(f"{t} Wrangler", "Austin, TX") for t in ("Alpha", "Beta", "Gamma", "Delta")]
    query = " | ".join(t for t, _ in jobs)
    counts = []
    for _ in range(3):
        asked: list = []
        assert not run_kept(wd_towns(asked, jobs), companies=(ORDINARY_WD,), query=query)["results"]
        counts.append(len(asked))
        wall.now += 43200
    assert counts == [5, 4, 4]  # (4: what it took before)
    # an opening put up there since is found the same day, with nothing asked for it alone, and the site is then asked
    # as any other
    jobs.append(("Beta Wrangler II", "Phoenix, AZ"))
    out = run_kept(wd_towns([], jobs), companies=(ORDINARY_WD,), query=query)
    assert [r["title"] for r in out["results"]] == ["Beta Wrangler II"]
    asked = []
    run_kept(wd_towns(asked, jobs), companies=(ORDINARY_WD,), query=query)
    assert asked[0] == ("", False)


def test_no_request_starts_in_a_rest_or_with_another_after_waiting_its_place(clock):
    """A data centre's turn is taken before a place among its requests at once, so a rest is never stood through with a
    place in hand; one begun while a request waited its place is waited out, and those let go together start apart."""
    from job_apply import search as search_module

    url = "https://t.wd1.myworkdayjobs.com/x"
    starts: list[float] = []

    async def one(hold: float) -> None:
        async with search_module.centre_place(url) as may_go:
            assert may_go
            starts.append(clock.now)
            await search_module.asyncio.sleep(hold)

    async def go() -> None:
        search_module.rest_workday(url, 1)  # (limited from now on: its requests start apart)
        first = [asyncio.ensure_future(one(10)) for _ in range(4)]
        later = [asyncio.ensure_future(one(1)) for _ in range(4)]
        await search_module.asyncio.sleep(5)
        search_module.rest_workday(url, 20)  # (another begins, the four still out and four waiting a place)
        await asyncio.gather(*first, *later)

    asyncio.run(go())
    assert len(starts) == 8 and not [s for s in starts if s < 1 or 5 < s < 25], starts
    assert min(b - a for a, b in zip(starts, starts[1:])) >= search_module.WORKDAY_PAUSE - 1e-6


# ----------------------------------------------------------------- the review of the search package


TOWN_WD = WD_FACETS  # (the filter lists towns, not the state)


def wd_towns(asked: list, jobs: list[tuple[str, str]]):
    """A Workday site whose locations filter lists the towns that have openings under the search text; `jobs` are
    (title, town), read when asked. The filter's ids are "loc-<town>"."""
    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append((body["searchText"], bool(body["appliedFacets"])))
        hits = [j for j in jobs if body["searchText"].casefold() in j[0].casefold()]
        ids = body["appliedFacets"].get("locations")
        got = [j for j in hits if not ids or f"loc-{j[1]}" in ids]
        out = {"total": len(got), "jobPostings": [
            {"title": t, "externalPath": f"/job/X/R{jobs.index((t, w))}", "locationsText": w}
            for t, w in got[body["offset"]:body["offset"] + 20]]}
        if not body["appliedFacets"] and body["offset"] == 0:
            out["facets"] = [{"facetParameter": "locations", "descriptor": "Locations", "values": [
                {"descriptor": w, "id": f"loc-{w}", "count": sum(j[1] == w for j in hits)}
                for w in sorted({w for _, w in hits})]}]
        return httpx.Response(200, json=out)
    return answer


def test_a_workday_search_of_one_or_two_titles_asks_no_more_than_it_did(wall, unpaced):
    """A lookup with no title, then the title itself, was one request more for every ordinary Workday employer."""
    jobs = [("Alpha Wrangler", "Chandler, AZ"), ("Beta Wrangler", "Chandler, AZ")]
    for query, most in (("Alpha Wrangler", 2), ("Alpha Wrangler | Beta Wrangler", 4)):
        config.site_facts_path().unlink(missing_ok=True)
        for day in (0, 1):
            asked: list = []
            out = run_kept(wd_towns(asked, jobs), companies=(ORDINARY_WD,), query=query)
            assert len(asked) <= most and len(out["results"]) == len(query.split("|")), asked
    # ... and where the filter is the state's own, kept, one request a title, found or not
    config.site_facts_path().unlink(missing_ok=True)
    for _ in range(2):
        asked = []
        run_kept(workday_of(asked, total=5, titles=("Alpha Wrangler",)), companies=(ORDINARY_WD,),
                 query="Alpha Wrangler")
    assert len(asked) == 1 and asked[0][0] == "Alpha Wrangler"


def test_a_workday_town_that_had_no_openings_when_looked_up_is_found_the_next_day(wall, unpaced):
    """The filter's ids were kept a week: a list of towns is only the towns with openings that day."""
    for first in ([("Alpha Wrangler", "Chandler, AZ")], [("Alpha Wrangler", "Austin, TX")] * 100):
        config.site_facts_path().unlink(missing_ok=True)
        jobs = list(first)
        query = "Alpha Wrangler | Beta Wrangler | Gamma Wrangler | Delta Wrangler"
        run_kept(wd_towns([], jobs), companies=(ORDINARY_WD,), query=query)
        jobs.append(("Alpha Wrangler II", "Phoenix, AZ"))
        wall.now += 86400
        out = run_kept(wd_towns([], jobs), companies=(ORDINARY_WD,), query=query)
        assert "Alpha Wrangler II" in [r["title"] for r in out["results"]]


def test_a_first_title_with_nothing_in_the_state_says_nothing_of_the_next_titles(wall, unpaced):
    jobs = [("Alpha Wrangler", "Austin, TX"), ("Beta Wrangler", "Phoenix, AZ")]
    out = run_kept(wd_towns([], jobs), companies=(ORDINARY_WD,), query="Alpha Wrangler | Beta Wrangler")
    assert [r["title"] for r in out["results"]] == ["Beta Wrangler"]


@pytest.mark.parametrize("status", [403, 429])
def test_a_site_that_refuses_isnt_asked_the_other_titles(wall, unpaced, status):
    asked: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["searchText"])
        return httpx.Response(status, headers={"Retry-After": "3600"} if status == 429 else {})

    out = run_kept(answer, companies=({"name": "Other Co", "search": {"workday": "https://otherco.wd3.myworkdayjobs.com/x"
                                       }},), query="Alpha Wrangler | Beta Wrangler | Gamma Wrangler")
    assert len(asked) == 1
    assert "the site refused, so its other 2 searches weren't tried" in out["errors"]["Other Co"]


def test_an_eightfold_site_that_ignores_the_place_costs_no_request_more(wall, unpaced):
    """It read the state's 200 rows, saw openings elsewhere, and read the same 200 again without the state."""
    asked: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        asked.append(q["location"])
        start = int(q["start"])
        return httpx.Response(200, json={"data": {"count": 400, "positions": [
            {"name": "Alpha Wrangler", "id": i, "locations": ["Phoenix, AZ" if i % 20 == 0 else "Austin, TX"]}
            for i in range(start, start + 10)]}})

    run_kept(answer, companies=(EIGHTFOLD,), query="Alpha Wrangler")
    assert sum(bool(a) for a in asked) == 1 and len(asked) == 20


def test_one_opening_elsewhere_doesnt_throw_away_an_eightfold_states_answer(wall, unpaced):
    here = [{"name": f"{t} Wrangler {i}", "id": f"{t}{i}", "locations": ["Phoenix, AZ"]}
            for t in ("Alpha", "Beta") for i in range(3)]
    over_there = [{"name": "Beta Wrangler Border", "id": "b", "locations": ["Blythe, CA"]}]
    rest = [{"name": f"{t} Wrangler TX {i}", "id": f"x{t}{i}", "locations": ["Austin, TX"]}
            for t in ("Alpha", "Beta") for i in range(40)]

    def answer(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        rows = [r for r in (here + over_there if q["location"] else rest + here) if q["query"].casefold()
                in r["name"].casefold()]
        start = int(q["start"])
        return httpx.Response(200, json={"data": {"count": len(rows), "positions": rows[start:start + 10]}})

    for _ in range(2):
        out = run_kept(answer, companies=(EIGHTFOLD,), query="Alpha Wrangler | Beta Wrangler")
        assert len(out["results"]) == 6


def test_remote_openings_of_an_ordinary_employer_are_still_found(wall, unpaced):
    """A read by distance or by state holds no opening whose place is only "Remote, United States"."""
    def oracle_answer(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url)).split("finder=", 1)[1]
        said = dict(re.findall(r"(\w+)=([^,;]*)", url))
        rows = [("1", "Alpha Wrangler", "Chandler, AZ, United States"),
                ("2", "Alpha Wrangler Remote", "Remote, United States")]
        item: dict = {"locationsFacet": ORACLE_FACET}
        if "radius" in said:
            item.update(Latitude=float(said["latitude"]), Longitude=float(said["longitude"]),
                        Radius=float(said["radius"]))
        if "radius" in said or "selectedLocationsFacet" in said:
            rows = rows[:1]
        if "selectedLocationsFacet" in said:
            item["SelectedLocationsFacet"] = said["selectedLocationsFacet"]
        item.update(TotalJobsCount=len(rows), requisitionList=[
            {"Id": i, "Title": t, "PrimaryLocation": w} for i, t, w in rows])
        return httpx.Response(200, json={"items": [item]})

    def eightfold_answer(request: httpx.Request) -> httpx.Response:
        rows = [{"name": "Alpha Wrangler", "id": 1, "locations": ["Phoenix, AZ"]},
                {"name": "Alpha Wrangler Remote", "id": 2, "locations": ["Remote, United States"]}]
        rows = rows[:1] if request.url.params["location"] else rows
        return httpx.Response(200, json={"data": {"count": len(rows),
                                                  "positions": rows[int(request.url.params["start"]):]}})

    for answer, company, kw in ((oracle_answer, ORDINARY_ORACLE, {}),
                                (oracle_answer, ORDINARY_ORACLE, {"near": ORACLE_HOME, "within": 25}),
                                (eightfold_answer, EIGHTFOLD, {})):
        out = run_kept(answer, companies=(company,), query="Alpha Wrangler | Beta Wrangler", **kw)
        assert sorted(r["title"] for r in out["results"]) == ["Alpha Wrangler", "Alpha Wrangler Remote"], company


def test_an_oracle_search_of_one_title_is_asked_by_the_title(wall, unpaced):
    """By place, the site's whole area was read whatever the title found: five requests where one did."""
    asked: list[str] = []
    out = run_kept(oracle_around(asked, finds=200), companies=(ORDINARY_ORACLE,), query="Alpha Wrangler",
                   near=ORACLE_HOME, within=25)
    assert len(asked) == 1 and "keyword=%22" not in asked[0] and 'keyword="Alpha Wrangler"' in asked[0]
    assert out["results"]


def test_an_oracle_site_that_gives_fewer_a_page_than_asked_is_never_cut_short(wall, unpaced):
    """8 pages of the 25 it gave read 200 of 501, and the opening at the end was missed with no word."""
    jobs = [f"Clerk {i}" for i in range(500)] + ["Alpha Wrangler"]
    asked: list[str] = []
    inner = hourly_oracle_answer(asked, jobs)

    def answer(request: httpx.Request) -> httpx.Response:
        said = unquote(str(request.url))
        if 'keyword="' in said:
            asked.append(said.split("finder=", 1)[1])
            word = re.search(r'keyword="([^"]*)"', said).group(1)  # type: ignore[union-attr]
            got = [{"Id": str(n), "Title": t, "PrimaryLocation": AZ_WHERE} for n, t in enumerate(jobs) if word in t]
            start = int((re.search(r"offset=(\d+)", said) or [0, 0])[1])
            return httpx.Response(200, json={"items": [{"TotalJobsCount": len(got),
                                                        "requisitionList": got[start:start + 25]}]})
        return inner(httpx.Request("GET", str(request.url).replace("limit=200", "limit=25")))

    # an employer that isn't hourly: 200 openings a title, 25 at a time, as ever, and no read by place on top of them
    other = {"name": "Small Pages Co", "search": {"oracle": {"host": "small.fa.us2.oraclecloud.com", "site": "CX_1"}}}
    out = run_kept(answer, companies=(other,), query="Clerk | Alpha Wrangler", limit=60)
    assert len(asked) == 8 + 1 and all("keyword=" in a for a in asked)
    assert "Alpha Wrangler" in [r["title"] for r in run_kept(answer, companies=(other,), query="Alpha Wrangler")[
        "results"]]
    asked.clear()
    other["hourly"] = True
    out = run_kept(answer, companies=(other,), query="Alpha Wrangler | Beta Wrangler")
    assert "Alpha Wrangler" in [r["title"] for r in out["results"]]
    first = len(asked)
    asked.clear()
    run_kept(answer, companies=(other,), query="Alpha Wrangler | Beta Wrangler")
    assert len(asked) <= first


def test_a_phenom_site_that_gives_fewer_than_asked_loses_none_in_the_middle(wall, unpaced):
    asked: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body["from"])
        return httpx.Response(200, json={"refineSearch": {"status": 200, "totalHits": 150, "data": {"jobs": [
            {"jobId": str(i), "title": "Alpha Wrangler", "multi_location": ["Phoenix, Arizona, United States"]}
            for i in range(body["from"], min(150, body["from"] + 50))]}}})

    company = {"name": "Ph", "hourly": True, "search": {"phenom": "careers.example.com"}}
    out = run_kept(answer, companies=(company,), query="Alpha Wrangler", limit=500)
    assert asked == [0, 50, 100] and len(out["results"]) == 150


def test_workday_places_are_read_until_enough_of_them_are_in_the_area(wall, unpaced):
    """The first 10 "2 Locations" rows were read; those in Texas dropped, and unread ones listed instead."""
    read: list[int] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            i = int(request.url.path.rsplit("R", 1)[1])
            read.append(i)
            return httpx.Response(200, json={"jobPostingInfo": {
                "location": "Austin, TX", "additionalLocations": ["Dallas, TX"] if i < 12 else ["Phoenix, AZ"]}})
        body = json.loads(request.content)
        return httpx.Response(200, json={"total": 60, "jobPostings": [
            {"title": "Alpha Wrangler", "externalPath": f"/job/X/R{i}", "locationsText": "2 Locations"}
            for i in range(body["offset"], min(60, body["offset"] + 20))]})

    out = run_kept(answer, companies=(ORDINARY_WD,), query="Alpha Wrangler", limit=10)
    assert len(read) == 20 and len(out["results"]) == 10
    assert sum("Phoenix" in r["location"] for r in out["results"]) == 8


def test_an_eightfold_site_that_answers_nothing_is_not_asked_for_the_state_too(wall, unpaced):
    """A title asked for without the place that is never answered: the same three tries again, for the state, took an
    employer whose site is down to its two minutes' end."""
    asked: list = []

    def silent(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["location"])
        raise httpx.ReadTimeout("nothing came", request=request)
    out = run_kept(silent, companies=(EIGHTFOLD,), query="Alpha Wrangler")
    assert asked == [""] * 3 and "ReadTimeout" in out["errors"]["Eight Co"]


@pytest.mark.parametrize("status, headers, refused", [
    (403, {}, True), (429, {}, True), (401, {}, True), (202, {}, True), (500, {}, False), (404, {}, False)])
def test_an_employer_whose_site_refused_is_named_before_its_answer_is_told(unpaced, monkeypatch, status, headers,
                                                                          refused):
    """A refusal, or a bot check (this kind of site's says 202), so nothing more is asked of it (recommend)."""
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    said: list[str] = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: httpx.Response(status, headers=headers))) as client:
            await search_companies("Alpha Wrangler", location="AZ", client=client, companies=[
                {"name": "Tale Co", "search": {"talemetry": "https://jobs.example.com"}}],
                on_refused=lambda name: said.append(f"refused {name}"),
                on_found=lambda name, rows, error: said.append(f"told {name}"))
    asyncio.run(go())
    assert said == ["refused Tale Co"] * refused + ["told Tale Co"]


def test_a_bot_check_after_some_pages_names_the_employer_as_refusing_and_keeps_what_was_read(unpaced, monkeypatch):
    monkeypatch.setattr(search_module, "CAREERPAGES_PAUSE", 0)
    monkeypatch.setattr(search_module, "_CHALLENGED", {})
    asked: list[str] = []
    row = ('<table><tbody><tr role="link" data-job-url="https://jobs.example.com/jobs/1"><td>'
           '<a aria-label="Title: Alpha Wrangler" href="https://jobs.example.com/jobs/1">Alpha Wrangler</a></td>'
           '<td><ul><li aria-label="Location: PHOENIX">PHOENIX</li></ul></td></tr></tbody></table>')

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["query"])
        return (httpx.Response(200, text=row) if len(asked) == 1
                else httpx.Response(202, headers={"x-amzn-waf-action": "challenge"}))
    refused: list[str] = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search_companies("Alpha Wrangler | Beta Wrangler", location="AZ", client=client, companies=[
                {"name": "State Co", "search": {"careerpages": {"url": "https://jobs.example.com", "state": "AZ"}}}],
                on_refused=refused.append)
    out = asyncio.run(go())
    assert [r["title"] for r in out["results"]] == ["Alpha Wrangler"]
    assert refused == ["State Co"] and len(asked) == 2


# ------------------------------------------------- a site's refusal with openings in hand

def two_sites(asked: list, bad: str, status: int):
    """An employer with two Workday sites, one opening a title on each; `bad` refuses."""
    def answer(request: httpx.Request) -> httpx.Response:
        site = "Other" if "other.wd5" in str(request.url) else "Exp" if "/Exp/" in str(request.url) else "Entry"
        asked.append(site)
        if site == bad:
            return httpx.Response(status, headers={"Retry-After": "60"} if status == 429 else {})
        return httpx.Response(200, json={"total": 1, "jobPostings": [{
            "title": f"{json.loads(request.content)['searchText']} {site}", "locationsText": "Phoenix, AZ",
            "externalPath": f"/job/X/{site}-{json.loads(request.content)['searchText']}"}]})
    return answer


TWO_SITES = {"name": "Two Co", "search": {"workday": ["https://two.wd3.myworkdayjobs.com/Exp",
                                                      "https://two.wd3.myworkdayjobs.com/Entry"]}}
OTHER_CO = {"name": "Other Co", "search": {"workday": "https://other.wd5.myworkdayjobs.com/External"}}


@pytest.mark.parametrize("query, untried", [
    ("Alpha Wrangler", 0), ("Alpha Wrangler | Beta Wrangler | Gamma Wrangler", 2)])
@pytest.mark.parametrize("status", [401, 403, 429])
@pytest.mark.parametrize("bad", ["Exp", "Entry"])
def test_one_of_an_employers_two_sites_refusing_is_said_and_every_other_opening_comes(wall, unpaced, bad, status,
                                                                                     query, untried):
    """With a title left to ask it raised an IndexError, and Find jobs returned no employer's openings; with none left
    the refusal wasn't said, so the refusing site's openings from before went."""
    asked: list = []
    out = run_kept(two_sites(asked, bad, status), companies=(TWO_SITES, OTHER_CO), query=query)
    good = "Entry" if bad == "Exp" else "Exp"
    titles = {r["title"] for r in out["results"]}
    assert "Alpha Wrangler Other" in titles
    # (a 429 rests the data centre they share: the second site isn't asked)
    assert (f"Alpha Wrangler {good}" in titles) is not (bad == "Exp" and status == 429)
    assert set(out["errors"]) == {"Two Co"} and f"HTTP {status}" in out["errors"]["Two Co"]
    assert ("weren't tried" in out["errors"]["Two Co"]) is bool(untried)
    assert not [r for r in out["results"] if r["company"] == "Two Co" and "Beta" in r["title"]]


def test_both_of_an_employers_sites_refusing_ends_its_search(wall, unpaced):
    asked: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(403)
    out = run_kept(answer, companies=(TWO_SITES,), query="Alpha Wrangler | Beta Wrangler | Gamma Wrangler")
    assert len(asked) == 2 and "its other 2 searches weren't tried" in out["errors"]["Two Co"]


@pytest.mark.parametrize("empty_at", [1, 2])
@pytest.mark.parametrize("answer_of", ["nothing found", "nothing said"])
def test_one_empty_answer_of_a_workday_site_never_hides_its_openings_after_that_search(wall, unpaced, empty_at,
                                                                                       answer_of):
    """The lookup's one empty answer was kept a week as "this site has no filter for the place": every search after it
    read each title's first openings across the country, and the state's past those were left out, with nothing said."""
    asked: list = []
    titles = {"Alpha Wrangler": 6, "Beta Wrangler": 6, "Gamma Wrangler": 6}
    inner, sent = workday_titles([], titles, others=90), []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(1)
        if len(sent) == empty_at:
            return httpx.Response(200, json={"total": 0, "jobPostings": []} if answer_of == "nothing found" else {})
        return inner(request)
    found = []
    for _ in range(2):
        found.append(len(workday_search(asked, answer, list(titles))))
        wall.now += 13 * 3600
    assert found[1] == 18, found


def test_a_talemetry_sites_bot_check_after_a_page_is_said_and_every_other_opening_comes(wall, unpaced):
    row = ('<div class="jobs-section__item"><h4><a href="/jobs/{0}-x">Alpha Wrangler</a></h4><div class="jobcardtext">'
           '<i class="fa-map-marker"></i>Phoenix, AZ</div></div>')

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host != "jobs.example.com":
            return two_sites([], "", 0)(request)
        if request.url.params["page"] == "1":
            return httpx.Response(200, text="<p>25 jobs found</p>" + "".join(row.format(n) for n in range(25)))
        return httpx.Response(202, headers={"x-amzn-waf-action": "challenge"})
    out = run_kept(answer, companies=({"name": "Tale Co", "search": {"talemetry": "https://jobs.example.com"}},
                                      OTHER_CO), query="Alpha Wrangler | Beta Wrangler")
    assert {r["company"] for r in out["results"]} == {"Tale Co", "Other Co"}
    assert "bot check" in out["errors"]["Tale Co"] and "the site refused" in out["errors"]["Tale Co"]


@pytest.mark.parametrize("company", ["ordinary", "hourly"])
def test_a_workday_site_that_refuses_a_postings_place_is_asked_no_more(wall, unpaced, company):
    """Each "3 Locations" posting's call was refused, and the next one, and the next title, asked all the same."""
    asked: list = []
    inner = workday_of([], total=60, where="3 Locations", titles=("Alpha Wrangler",))

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.method)
        return httpx.Response(403) if request.method == "GET" else inner(request)
    who = ORDINARY_WD if company == "ordinary" else HOURLY_WD
    refused: list[str] = []
    out = run_kept(answer, companies=(who,), on_refused=refused.append)
    assert asked.count("GET") <= 4 and "POST" not in asked[asked.index("GET"):]  # (4: those sent together)
    assert out["results"] and refused == [who["name"]] and "HTTP 403" in out["errors"][who["name"]]
    if company == "hourly":  # (its whole list was in hand: kept its few hours, so it isn't asked again any sooner)
        asked.clear()
        assert run_kept(answer, companies=(who,))["results"] and asked == []


@pytest.mark.parametrize("status", [401, 403, 429])
def test_one_postings_refusal_ends_its_employers_search(wall, unpaced, status):
    """A refusal is never asked past: what was found by then is listed, and the refusal said."""
    asked: list = []
    titles = {"Alpha Wrangler": 6, "Beta Wrangler": 6, "Gamma Wrangler": 6}
    inner = workday_titles(asked, titles, others=90)
    shut: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            shut.append(1)
            return httpx.Response(status, headers={"Retry-After": "3600"} if status == 429 else {})
        out = inner(request)
        if json.loads(request.content)["appliedFacets"]:
            out = httpx.Response(200, json={**out.json(), "jobPostings": [
                {**p, "locationsText": "3 Locations"} if p["title"].endswith(" 0") else p
                for p in out.json()["jobPostings"]]})
        return out
    refused: list[str] = []
    out = run_kept(answer, companies=(ORDINARY_WD,), query=" | ".join(titles), on_refused=refused.append)
    assert len(out["results"]) == 6 and len(shut) == 1 and refused == ["Plain Co"]
    assert f"HTTP {status}" in out["errors"]["Plain Co"]


def test_a_titles_own_answer_that_lists_no_place_in_the_area_has_no_places_read(wall, unpaced):
    """Where the site's filter counts openings but finds none, each title is asked for without it: a title whose answer
    lists its places, all in Texas, had its "3 Locations" postings read one by one."""
    asked: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            asked.append("GET")
            return httpx.Response(200, json={"jobPostingInfo": {"location": "Austin, TX"}})
        body = json.loads(request.content)
        asked.append(body["searchText"])
        if body["appliedFacets"]:
            return httpx.Response(200, json={"total": 0, "jobPostings": []})
        place = "Texas" if body["searchText"] else "Arizona"
        return httpx.Response(200, json={"total": 5, "facets": [{"facetParameter": "locations", "values": [
            {"descriptor": place, "id": place, "count": 5}]}], "jobPostings": [
                {"title": f"{body['searchText']} {n}", "externalPath": f"/job/X/R{n}{body['searchText']}",
                 "locationsText": "3 Locations"} for n in range(5)]})
    run_kept(answer, companies=(ORDINARY_WD,), query="Alpha Wrangler | Beta Wrangler | Gamma Wrangler")
    assert asked == ["", "", "Alpha Wrangler", "Beta Wrangler", "Gamma Wrangler"]

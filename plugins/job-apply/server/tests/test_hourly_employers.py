"""The hourly employers: the chains that both Phoenix and Las Vegas tick (hourly-chains), Phoenix's own
(phoenix-hourly-local), the old list name a person's file may still hold, the employers added on Dec 25, and the job
titles chains really use."""

import asyncio
import importlib.util
import sys
from pathlib import Path

import httpx
import pytest
import yaml

from job_apply import config, places, search

SCRIPTS = Path(__file__).parent.parent / "scripts"
_spec = importlib.util.spec_from_file_location("live_identity", SCRIPTS / "live_identity.py")
li = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("live_identity", li)
_spec.loader.exec_module(li)

# the employers `phoenix-hourly` named before it was split: a person who has it keeps every one
BEFORE = {"Lowe's", "TJX (TJ Maxx, Marshalls, HomeGoods)", "Petco", "Goodwill of Central and Northern Arizona",
          "Dollar Tree", "Family Dollar", "Dutch Bros", "Texas Roadhouse", "Safeway (Albertsons)", "Marriott",
          "Michaels", "Five Below", "Macy's", "Topgolf", "Sysco", "Chewy", "City of Scottsdale",
          "Fry's Food Stores (Kroger)", "Bashas' (Food City, AJ's Fine Foods)", "WinCo Foods", "Natural Grocers",
          "AutoZone", "Panera Bread", "Starbucks", "Five Guys", "Target", "Hilton", "Circle K"}
ADDED = {"Walmart": "walmart.wd504.myworkdayjobs.com", "Dollar General": "ibxwjb.fa.ocs.oraclecloud.com",
         "O'Reilly Auto Parts": "oreillyauto.wd1.myworkdayjobs.com", "CVS Health": "cvshealth.wd1.myworkdayjobs.com",
         "Dick's Sporting Goods": "dickssportinggoods.wd1.myworkdayjobs.com"}
PHOENIX_ONLY = {"Goodwill of Central and Northern Arizona", "City of Scottsdale", "Fry's Food Stores (Kroger)",
                "Bashas' (Food City, AJ's Fine Foods)"}


def _names(lists):
    (config.home() / "companies.yaml").write_text(yaml.safe_dump({"lists": lists}), encoding="utf-8")
    return [c["name"] for c in search.load_companies()]


def test_a_person_with_the_old_hourly_list_keeps_every_employer_they_had(job_apply_home):
    names = _names(["phoenix-hourly"])
    assert BEFORE | set(ADDED) == set(names) and len(names) == len(set(names))
    assert all(c["hourly"] for c in search.load_companies())
    assert search.search_area()["lists"] == ["hourly-chains", "phoenix-hourly-local"]  # (both shown ticked)
    saved = search.set_search_area(lists=["phoenix-hourly", "las-vegas"])  # (and the old name can still be given)
    assert saved["lists"] == ["hourly-chains", "phoenix-hourly-local", "las-vegas"]


def test_las_vegas_ticks_the_chains_and_never_phoenixs_own(job_apply_home):
    chains = _names(["hourly-chains"])
    assert set(chains) == (BEFORE | set(ADDED)) - PHOENIX_ONLY
    assert set(_names(["phoenix-hourly-local"])) == PHOENIX_ONLY
    everywhere = _names(["hourly-chains", "phoenix-hourly-local", "las-vegas", "phoenix-metro"])
    assert len(everywhere) == len(set(everywhere))  # (no employer searched twice)
    assert search.PATH_LISTS["hourly"] == ["hourly-chains", "phoenix-hourly-local"]
    assert search.LIST_AREAS["hourly-chains"] == ["Phoenix", "Las Vegas"]


def test_the_added_employers_are_searched_and_none_is_called_handled():
    lists = search.employer_lists()
    entries = {c["name"]: c for name in ("hourly-chains", "phoenix-metro")
               for c in yaml.safe_load(lists[name].read_text(encoding="utf-8"))["companies"]}
    for name, host in {**ADDED, "DriveTime": "drivetime.wd1.myworkdayjobs.com",
                       "WM": "emcm.fa.us2.oraclecloud.com",
                       "Honeywell Aerospace": "icfcjb.fa.ocs.oraclecloud.com",
                       "Honeywell": "ibqbjb.fa.ocs.oraclecloud.com"}.items():
        assert host in str(entries[name]["search"]) and (
            name == "Honeywell" or host in entries[name]["careers_url"]), name
    assert not {n.casefold() for n in [*ADDED, "DriveTime", "WM", "Honeywell Aerospace"]} & config.handled_employers()


@pytest.mark.parametrize("posted, title", [
    ("In-Store Shopper", "Personal Shopper"), ("Personal Shopper", "Personal Shopper"),
    ("Warehouse - Nights", "Warehouse Worker"), ("Hourly Warehouse Operations", "Warehouse Worker"),
    ("Merchandise Processor", "Merchandise Processor"), ("Fuel Center Clerk", "Fuel Center Clerk"),
    ("Produce/Clerk", "Produce Clerk"), ("Bakery / Clerk", "Bakery Clerk"), ("Deli/Clerk (Part Time)", "Deli Clerk"),
    ("Server Assistant", "Server Assistant"), ("Busser", "Busser"), ("Food Runner", "Food Runner"),
    ("Donation Attendant", "Donation Attendant"), ("Prep Cook", "Prep Cook"),
    ("Front End Checkout Team Associate", "Cashier"), ("Cafe Associate", "Cafe Associate"),
    ("Member Specialist", "Member Specialist")])
def test_a_title_chains_use_is_the_job_of_the_kind(posted, title):
    assert any(title in kind["titles"] for kind in config.job_kinds())
    assert search.target_hit(posted, [title], {title.casefold()}) == title


@pytest.mark.parametrize("posted", ["Warehouse Manager", "Warehouse Supervisor - Nights", "Warehouse Clerk",
                                    "Data Warehouse"])
def test_warehouse_alone_is_only_the_whole_of_a_title(posted):
    assert search.target_hit(posted, ["Warehouse Worker"], {"warehouse worker"}) is None


@pytest.mark.parametrize("posted", ["Catering Lead", "Shift Lead", "Meat Cutter"])
def test_a_title_left_out_is_no_kinds_title(posted):
    titles = [t for kind in config.job_kinds() for t in kind["titles"]]
    assert search.target_hit(posted, titles, {t.casefold() for t in titles}) is None


# ------------------------------------------------------------------ the live check's search
def test_each_employer_is_asked_for_its_own_lists_role():
    roles = li.search_roles()
    assert roles["KLA"] == "technician" and roles["MGM Resorts"] == "it" and roles["Banner Health"] == "hr"
    assert roles["Walmart"] == roles["City of Scottsdale"] == "retail"
    assert roles["Circle K"] == "retail"  # (on the head-office list too: its store jobs, as it is searched)


def test_one_data_centres_employers_are_in_one_group():
    def site(name, host):
        return {"name": name, "search": {"workday": f"https://{name}.{host}/x"}}
    companies = [site("a", "wd1.myworkdayjobs.com"), site("b", "wd5.myworkdayjobs.com"), {"name": "c", "search": {}},
                 site("d", "wd1.myworkdayjobs.com"),
                 {"name": "e", "search": {"workday": ["https://e.wd5.myworkdayjobs.com/a",
                                                      "https://e.wd3.myworkdayjobs.com/b"]}},
                 site("f", "wd3.myworkdayjobs.com"), {"name": "g", "search": {"greenhouse": "g"}}]
    groups = [[c["name"] for c in g] for g in li.data_centre_groups(companies, 3)]
    assert sorted(n for g in groups for n in g) == list("abcdefg")
    where = {n: i for i, g in enumerate(groups) for n in g}
    assert where["a"] == where["d"] and where["b"] == where["e"] == where["f"]


def test_a_site_that_counts_openings_and_keeps_none_is_said(job_apply_home):
    """search_companies says what the site counted where it kept nothing: here its two openings in the area are
    elsewhere by their own words."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"refineSearch": {"status": 200, "totalHits": 2, "data": {"jobs": [
            {"title": "Cashier", "jobId": "1", "multi_location": ["Austin, Texas, United States"]}]}}})

    company = {"name": "Example Store", "hourly": True, "search": {"phenom": {"host": "careers.example.com"}}}

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await search.search_companies("Cashier", location="AZ", client=client, companies=[company],
                                                 fresh=True)

    out = asyncio.run(run())
    assert out["results"] == [] and out["none_kept"] == {"Example Store": 2}


@pytest.mark.parametrize("said_back, count", [(True, 123), (False, None)])
def test_an_oracle_site_is_counted_by_distance_in_one_request(said_back, count):
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        item = {"TotalJobsCount": 123, "requisitionList": []}
        if said_back:
            item.update(Latitude=33.3062, Radius=25.0)
        return httpx.Response(200, json={"items": [item]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            home = places.Place("Chandler", "AZ", 33.3062, -111.8413)
            site = {"host": "x.fa.us2.oraclecloud.com", "site": "CX_1"}
            return await search.oracle_area_count(site, home, 25, client)

    assert asyncio.run(run()) == count
    assert len(asked) == 1 and "radius=25" in asked[0] and "limit=1," in asked[0]

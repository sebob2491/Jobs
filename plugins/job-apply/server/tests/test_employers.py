"""Add an employer by its link (the Job Desk's "Add an employer": job_apply/employers.py): what a pasted link gives, the
one test search (never retried, never around a site's checks, never off the job system's own domains), and the line
it adds to the person's own employer list. Every request goes through httpx.MockTransport."""

import asyncio
import json

import httpx
import pytest
import yaml

from job_apply import config, employers, pipeline, search, systems
from job_apply.employers import CantSearch, derive

DATA = config.PLUGIN_ROOT / "data"
KINDS = ["workday", "greenhouse", "lever", "eightfold", "smartrecruiters", "oracle", "icims"]
OWN = "its own careers page"
ORACLE = "Oracle on its own address"
# The shipped employers whose careers address doesn't give their search (the others are reproduced from it). The test
# fails when one starts matching: the list stays honest.
KNOWN_DIFFERENT = {
    "Micron": "search host differs",
    "Northrop Grumman": "domain differs", "Starbucks": "domain differs",
    "Texas Instruments": ORACLE, "American Express": ORACLE, "Honeywell": ORACLE,
}
KNOWN_OWN_PAGE = [
    "Infineon", "Thermo Fisher Scientific", "MGM Resorts", "Caesars Entertainment", "Wynn Resorts",
    "Resorts World Las Vegas", "Golden Entertainment", "Light & Wonder", "Aristocrat", "Switch", "Allegiant Air",
    "NV Energy", "Las Vegas Valley Water District", "UNLV", "College of Southern Nevada", "Nevada State University",
    "Mission Support and Test Services (NNSS)", "Booz Allen Hamilton", "Mayo Clinic", "Charles Schwab", "USAA",
    "Capital One", "Vanguard", "Bank of America", "U.S. Bank", "Robert Half", "Grant Thornton", "BDO",
    "CliftonLarsonAllen (CLA)", "Baker Tilly", "Boeing", "GoDaddy", "Carvana", "Axon", "Republic Services", "U-Haul",
    "Circle K", "Taylor Morrison", "Lowe's",
]
KNOWN_DIFFERENT.update({name: OWN for name in KNOWN_OWN_PAGE})


def shipped():
    """Every entry of the shipped lists whose search is one of the seven kinds: (entry, kind, config)."""
    out = []
    for path in [DATA / "companies.yaml", *sorted((DATA / "lists").glob("*.yaml"))]:
        for entry in yaml.safe_load(path.read_text(encoding="utf-8"))["companies"]:
            for kind in KINDS:
                if kind in (entry.get("search") or {}):
                    out.append((entry, kind, entry["search"][kind]))
    return out


def same(kind, got, want):
    if kind == "workday":
        wants = want if isinstance(want, list) else [want]
        return any(str(got).lower().rstrip("/") == w.lower().rstrip("/") for w in wants)
    return got == want


def test_each_shipped_entrys_link_gives_its_search():
    reproduced, total = 0, 0
    for entry, kind, cfg in shipped():
        total += 1
        try:
            d = derive(entry["careers_url"])
            match = d.kind == kind and same(kind, d.cfg, cfg)
        except CantSearch:
            match = False
        if match:
            reproduced += 1
            assert entry["name"] not in KNOWN_DIFFERENT, f"{entry['name']} now matches: take it off KNOWN_DIFFERENT"
        else:
            assert entry["name"] in KNOWN_DIFFERENT, f"{entry['name']}'s link gives a different search"
    assert (reproduced, total) == (70, 116)
    assert len(KNOWN_DIFFERENT) == 45


def job_link(entry, kind, cfg):
    first = cfg[0] if isinstance(cfg, list) else cfg
    if kind == "workday":
        host, _, path = first.removeprefix("https://").partition("/")
        return [f"{first}/job/Phoenix-AZ/Example_R100", f"https://{host}/en-US/{path}/job/Phoenix-AZ/Example_R100"]
    if kind == "greenhouse":
        return [f"https://job-boards.greenhouse.io/{cfg}/jobs/4000000", f"https://boards.greenhouse.io/{cfg}/jobs/4000000",
                f"https://job-boards.greenhouse.io/embed/job_app?for={cfg}&token=4000000"]
    if kind == "lever":
        return [f"https://jobs.lever.co/{cfg}/0f8b6a2e-0000-4000-8000-000000000000"]
    if kind == "smartrecruiters":
        return [f"https://jobs.smartrecruiters.com/{cfg}/744000000000001-example"]
    if kind == "oracle":
        return [f"https://{cfg['host']}/hcmUI/CandidateExperience/en/sites/{cfg['site']}/job/100"]
    if kind == "icims":
        return [f"https://{cfg}.icims.com/jobs/1000/example/job"]
    return [f"https://{cfg['host']}/careers/job/100?domain={cfg['domain']}"]  # eightfold


def test_each_shipped_entrys_job_link_gives_its_search():
    count = 0
    for entry, kind, cfg in shipped():
        for link in job_link(entry, kind, cfg):
            d = derive(link)
            assert d.kind == kind and not d.guessed, (entry["name"], link)
            assert same(kind, d.cfg, cfg) if kind == "workday" else d.cfg == cfg, (entry["name"], link, d.cfg)
        count += 1
    assert count == 116


@pytest.mark.parametrize("link, why", [
    ("http://acme.wd1.myworkdayjobs.com/External", "not_https"),
    ("acme.wd1.myworkdayjobs.com/External", "not_https"),
    ("", "not_a_link"),
    ("https://acme.wd1.myworkdayjobs.com/Ex ternal", "not_a_link"),
    ("https://10.0.0.1/x", "not_a_link"),
    ("https://[::1]/", "not_a_link"),
    ("https://localhost/", "not_a_link"),
    ("https://user" + "@" + "acme.wd1.myworkdayjobs.com/x", "not_a_link"),  # (a name and a host: not an address)
    ("https://acme.wd1.myworkdayjobs.com:8443/x", "not_a_link"),
    ("https://www.carvana.com/careers", "own_site"),
    ("https://evil.example/acme.wd1.myworkdayjobs.com/External", "own_site"),
    ("https://acme.wd1.myworkdayjobs.com.evil.example/External", "own_site"),
    ("https://wd5.myworkday.com/acme/d/home.htm", "no_search"),
    ("https://acme.taleo.net/careersection/ex/jobsearch.ftl", "no_search"),
    ("https://acme.eightfold.ai/careers", "no_search"),
    ("https://careers.ti.com/en/sites/CX/job/1", "no_search"),
    ("https://acme.wd1.myworkdayjobs.com/Ext<script>", "no_search"),
    ("https://acme.wd1.myworkdayjobs.com/", "no_search"),
    ("https://boards.greenhouse.io/embed/job_app", "no_search"),
    ("https://www.axon.com/careers?gh_jid=1", "own_site"),
])
def test_links_that_cant_be_searched_say_why(link, why):
    with pytest.raises(CantSearch) as e:
        derive(link)
    assert e.value.why == why
    assert e.value.paste is (why in ("own_site", "no_search"))
    assert str(e.value) == employers.MESSAGES[why].format(host=link.split("/")[2] if link.count("/") > 1 else "")
    assert "—" not in str(e.value)


def test_a_long_link_and_odd_hosts_are_refused():
    with pytest.raises(CantSearch) as e:
        derive("https://jobs.lever.co/" + "a" * 2000)
    assert e.value.why == "not_a_link"
    with pytest.raises(CantSearch):
        derive("https://jobs.lever.co\\@evil.example/x")


# ---------------------------------------------------------------------------------- the mocked sites

GH_JOBS = {"jobs": [
    {"id": 1, "title": "Field Service Engineer II", "location": {"name": "Phoenix, AZ"}, "updated_at": "2026-11-20"},
    {"id": 2, "title": "Field Service Engineer I", "location": {"name": "Tempe, AZ"}, "updated_at": "2026-11-21"},
    {"id": 3, "title": "Accountant", "location": {"name": "Phoenix, AZ"}, "updated_at": "2026-11-21"},
]}
WD_POSTINGS = {"total": 1, "jobPostings": [{"title": "Field Service Engineer", "externalPath": "/job/Phoenix-AZ/X_R1",
                                            "locationsText": "Phoenix, AZ", "postedOn": "Posted Today"}]}


class Site:
    """A mocked network: every request the desk sends is kept; `answers` maps a URL (without its query) to a response
    or a function of the request."""

    def __init__(self, monkeypatch, answers):
        self.sent: list[httpx.Request] = []
        self.answers = answers
        monkeypatch.setattr(employers, "_client", self.client)

    def client(self):
        def handler(request):
            self.sent.append(request)
            answer = self.answers.get(str(request.url).split("?")[0])
            if answer is None:
                raise AssertionError(f"unexpected request {request.method} {request.url}")
            return answer(request) if callable(answer) else answer

        return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True,
                                 headers={"User-Agent": "test"})


def greenhouse(monkeypatch, token="axon", name="Axon", jobs=GH_JOBS):
    return Site(monkeypatch, {
        f"https://boards-api.greenhouse.io/v1/boards/{token}": httpx.Response(200, json={"name": name}),
        f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs": httpx.Response(200, json=jobs),
    })


def workday(monkeypatch, response=None):
    return Site(monkeypatch, {
        "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/External/jobs":
            response or httpx.Response(200, json=WD_POSTINGS),
    })


def run(coro):
    return asyncio.run(coro)


def own_file():
    return search.own_companies_path()


@pytest.fixture(autouse=True)
def titles():
    search.set_search_area(titles=["Field Service Engineer"])


def test_one_search_finds_openings_and_saves_the_employer(monkeypatch):
    site = greenhouse(monkeypatch)
    assert not own_file().exists()
    done = run(employers.add("https://job-boards.greenhouse.io/axon/jobs/4000000"))
    assert done["added"]["name"] == "Axon" and done["added"]["found"] == 2 and done["added"]["tried"]
    assert done["added"]["words"] == ("Found 2 openings at Axon for your job titles. "
                                      "Find jobs searches it from now on.")
    text = own_file().read_text(encoding="utf-8")
    lines = text.splitlines()
    assert 'lists: ["semiconductor-az"]' in lines
    item = json.loads(lines[-1].split("- ", 1)[1])
    assert item["name"] == "Axon" and item["search"] == {"greenhouse": "axon"} and item["ats"] == "greenhouse"
    assert item["careers_url"] == "https://job-boards.greenhouse.io/axon" and item["added"].startswith("20")
    assert set(item) == {"name", "careers_url", "ats", "search", "added"}
    names = [c["name"] for c in search.load_companies()]
    assert names[0] == "Axon" and "Applied Materials" in names  # (the semiconductor list is still searched)
    assert employers.added() == [{"name": "Axon", "found_at": "job-boards.greenhouse.io"}]
    assert search.search_area()["added"] == employers.added()
    # the same link again: already, and nothing more was sent for it
    sent = len(site.sent)
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://boards.greenhouse.io/axon"))
    assert e.value.why == "already" and "already searched" in str(e.value) and "your own employers" in str(e.value)
    assert len(site.sent) == sent


def test_the_words_for_how_many_were_found(monkeypatch):
    for jobs, words in [({"jobs": []}, "Found no openings at Axon for your job titles today. "),
                        ({"jobs": GH_JOBS["jobs"][:1]}, "Found 1 opening at Axon for your job titles. ")]:
        greenhouse(monkeypatch, jobs=jobs)
        done = run(employers.add("https://boards.greenhouse.io/axon"))
        assert done["added"]["words"] == words + "Find jobs searches it from now on."
        employers.remove("Axon")
    many = {"jobs": [{"id": i, "title": f"Field Service Engineer {i}"} for i in range(60)]}
    greenhouse(monkeypatch, jobs=many)
    done = run(employers.add("https://boards.greenhouse.io/axon"))
    assert done["added"]["found"] == 50 and done["added"]["words"].startswith("Found 50 or more openings at Axon")


def test_an_employer_on_a_shipped_list_is_already_searched(monkeypatch):
    site = workday(monkeypatch)
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://amat.wd1.myworkdayjobs.com/en-US/External/job/Phoenix-AZ/X_R1"))
    assert e.value.why == "already"
    assert str(e.value) == "Applied Materials is already searched: it's on Arizona chip makers and their suppliers."
    assert site.sent == []
    # the same name, another site
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://acme.wd1.myworkdayjobs.com/External", "Applied  Materials"))
    assert e.value.why == "already" and site.sent == []


OWN_FILE = """# My employers: keep these
lists: [phoenix-metro]   # the big ones too

companies:
  # the first
  - name: Example Fab
    careers_url: https://careers.example.com/
    ats: company_site

  - name: Other Works   # second
    careers_url: https://other.example.com/
    ats: company_site
    search:
      lever: otherworks
# the end
other: 1
"""


def test_a_file_the_person_wrote_keeps_every_line(monkeypatch):
    own_file().write_text(OWN_FILE, encoding="utf-8")
    greenhouse(monkeypatch, token="zzfab", name="Zz Fab")
    run(employers.add("https://boards.greenhouse.io/zzfab"))
    after = own_file().read_text(encoding="utf-8").splitlines(keepends=True)
    before = OWN_FILE.splitlines(keepends=True)
    assert [ln for ln in after if ln in before] == before  # every old line, in order
    assert len(after) == len(before) + 1
    at = after.index("      lever: otherworks\n") + 1
    assert after[at].startswith("  - {") and json.loads(after[at][4:])["name"] == "Zz Fab"  # (the list's last line)
    assert [c["name"] for c in yaml.safe_load("".join(after))["companies"]] == ["Example Fab", "Other Works", "Zz Fab"]
    employers.remove("Zz Fab")
    assert own_file().read_text(encoding="utf-8") == OWN_FILE
    # the person's hand-written one is never taken out
    with pytest.raises(ValueError) as e:
        employers.remove("Example Fab")
    assert str(e.value) == ("Example Fab was written into your employer list by hand, so the desk leaves it as it is.")
    assert own_file().read_text(encoding="utf-8") == OWN_FILE


def test_a_list_written_so_the_desk_cant_change_it_is_left_alone(monkeypatch):
    flow = "lists: [phoenix-metro]\ncompanies: [{name: A, careers_url: 'https://a.example.com/'}]\n"
    own_file().write_text(flow, encoding="utf-8")
    site = greenhouse(monkeypatch, token="zzfab", name="Zz Fab")
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://boards.greenhouse.io/zzfab"))
    assert e.value.why == "unchangeable"
    assert str(e.value) == "Your employer list is written in a way the desk can't change, so nothing was added."
    assert own_file().read_text(encoding="utf-8") == flow
    assert site.sent  # (the search was tried; nothing written)


@pytest.mark.parametrize("before, after_lines", [
    ("lists: [phoenix-metro]\ncompanies: []\n", None),
    ("lists: [phoenix-metro]\ncompanies:\n", None),
    ("lists: [phoenix-metro]\n", None),
    ("lists: [phoenix-metro]\r\ncompanies: [] # mine\r\n", None),
    ("", None),
])
def test_an_item_is_added_to_an_empty_or_missing_list_and_taken_out_again(before, after_lines):
    item = {"name": "Axon", "added": "2026-12-01", "search": {"greenhouse": "axon"}}
    out = config.add_list_item(before, "companies", item)
    assert yaml.safe_load(out)["companies"] == [item]
    assert out.splitlines()[-1].startswith("  - {") and ("\r\n" in out) == ("\r\n" in before)
    back = config.drop_list_item(out, "companies", "Axon")
    assert yaml.safe_load(back).get("companies") in ([], None)
    if "companies: []" in before:
        assert back == before


def test_a_dash_at_the_keys_own_indent_is_kept_in_step():
    text = "companies:\n- name: A\n  ats: company_site\nlists: []\n"
    out = config.add_list_item(text, "companies", {"name": "B"})
    assert out == 'companies:\n- name: A\n  ats: company_site\n- {"name": "B"}\nlists: []\n'


def test_dropping_needs_a_line_the_desk_added():
    text = 'companies:\n  - {"name": "A"}\n  - {"name": "B", "added": "2026-12-01"}\n'
    with pytest.raises(ValueError):
        config.drop_list_item(text, "companies", "A")
    assert config.drop_list_item(text, "companies", "B") == 'companies:\n  - {"name": "A"}\n'
    with pytest.raises(ValueError):
        config.add_list_item("companies: [{name: A}]\n", "companies", {"name": "B"})
    with pytest.raises(ValueError):
        config.add_list_item("companies: {a: 1}\n", "companies", {"name": "B"})


# --------------------------------------------------------------------------- manners and the guard


@pytest.mark.parametrize("response, why", [
    (httpx.Response(403, text="no"), "turned_away"),
    (httpx.Response(401, text="no"), "turned_away"),
    (httpx.Response(200, headers={"cf-mitigated": "challenge"}, text="<html>"), "turned_away"),
    (httpx.Response(429, headers={"Retry-After": "1"}), "turned_away"),
    (httpx.Response(502, text="bad gateway"), "no_answer"),
    (httpx.Response(200, text="<html>not json</html>"), "no_answer"),
])
def test_a_site_that_turns_the_search_away_is_tried_once(monkeypatch, response, why):
    site = Site(monkeypatch, {"https://boards-api.greenhouse.io/v1/boards/axon/jobs": response})
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://boards.greenhouse.io/axon", "Axon"))
    assert e.value.why == why
    assert len(site.sent) == 1
    assert not own_file().exists()
    if why == "turned_away":
        assert str(e.value) == ("Axon's site turned the search away, so the desk stopped there. It never gets around "
                                "a site's checks. You can still paste job links from it under Add job links.")
    else:
        assert str(e.value).startswith("Axon's site didn't answer the search, so nothing was added.")


def test_find_jobs_still_tries_three_times(monkeypatch):
    monkeypatch.setattr(search, "RETRY_DELAY", 0.0)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(502)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search.search_companies("field service", client=client,
                                                 companies=[{"name": "Axon", "search": {"greenhouse": "axon"}}])

    out = run(go())
    assert len(calls) == 3 and "HTTP 502" in out["errors"]["Axon"]
    assert not search.ONE_TRY.get()


def test_a_redirect_off_the_system_is_never_followed(monkeypatch):
    for target in ("http://127.0.0.1/", "https://evil.example/", "https://10.1.2.3/x", "https://localhost/",
                   "https://acme.wd1.myworkdayjobs.com.evil.example/"):
        site = workday(monkeypatch, httpx.Response(302, headers={"Location": target}))
        with pytest.raises(CantSearch) as e:
            run(employers.add("https://acme.wd1.myworkdayjobs.com/External", "Example Fab"))
        assert e.value.why == "no_answer", target
        assert len(site.sent) == 1, target
        assert not own_file().exists()


def test_a_request_to_another_workday_tenant_is_refused(monkeypatch):
    # (the guard allows the one host the search was derived for, not every host of its system)
    site = workday(monkeypatch, httpx.Response(307, headers={"Location": "https://other.wd1.myworkdayjobs.com/x"}))
    with pytest.raises(CantSearch):
        run(employers.add("https://acme.wd1.myworkdayjobs.com/External", "Example Fab"))
    assert len(site.sent) == 1


def test_the_guard_allows_each_systems_own_hosts_only():
    def allowed(link, url):
        guard = employers._guard(derive(link))
        try:
            run(guard(httpx.Request("GET", url)))
        except employers.OffSite:
            return False
        return True

    assert allowed("https://boards.greenhouse.io/axon", "https://boards-api.greenhouse.io/v1/boards/axon/jobs")
    assert not allowed("https://boards.greenhouse.io/axon", "http://boards-api.greenhouse.io/v1/boards/axon/jobs")
    assert not allowed("https://boards.greenhouse.io/axon", "https://boards-api.greenhouse.io:8443/x")
    assert not allowed("https://boards.greenhouse.io/axon", "https://evil.example/greenhouse.io")
    assert allowed("https://jobs.lever.co/acme", "https://api.lever.co/v0/postings/acme?mode=json")
    assert allowed("https://jobs.smartrecruiters.com/Acme", "https://api.smartrecruiters.com/v1/companies/Acme/postings")
    pod = "https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs"
    assert allowed(pod, "https://eeho.fa.us2.oraclecloud.com/hcmRestApi/x")
    assert not allowed(pod, "https://other.fa.us2.oraclecloud.com/hcmRestApi/x")
    ef = "https://careers.lamresearch.com/careers"
    assert allowed(ef, "https://careers.lamresearch.com/api/pcsx/search")
    assert not allowed(ef, "https://careers.lamresearch.com.evil.example/api")


def test_the_pasted_link_itself_is_never_fetched(monkeypatch):
    site = workday(monkeypatch)
    run(employers.add("https://acme.wd1.myworkdayjobs.com/en-US/External/job/Phoenix-AZ/Example_R100?utm=x",
                      "Example Fab"))
    assert {str(r.url).split("?")[0] for r in site.sent} == {
        "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/External/jobs"}
    assert all(r.headers["user-agent"] == "test" and r.method == "POST" for r in site.sent)


def test_the_real_client_sends_the_desks_own_name_and_the_guard():
    client = employers._client()
    assert client.headers["user-agent"] == employers.USER_AGENT and client.follow_redirects
    run(client.aclose())


# ------------------------------------------------------------------------------- names


def test_a_name_is_asked_when_the_site_doesnt_say_it(monkeypatch):
    site = workday(monkeypatch)
    done = run(employers.add("https://acme.wd1.myworkdayjobs.com/External/job/Phoenix-AZ/X_R1"))
    assert done == {"ask_name": True} and site.sent == [] and not own_file().exists()
    done = run(employers.add("https://acme.wd1.myworkdayjobs.com/External", "  Example   Fab "))
    assert done["added"]["name"] == "Example Fab" and done["added"]["found"] == 1
    assert [c["name"] for c in search.load_companies()][0] == "Example Fab"
    item = json.loads(own_file().read_text(encoding="utf-8").splitlines()[-1].split("- ", 1)[1])
    assert item["search"] == {"workday": "https://acme.wd1.myworkdayjobs.com/External"}
    assert item["careers_url"] == "https://acme.wd1.myworkdayjobs.com/External" and item["ats"] == "workday"
    # a typed name that can't be used is said, not saved
    for bad in ("<b>X</b>", "A", "x" * 81, "Bad{Name}"):
        with pytest.raises(CantSearch) as e:
            run(employers.add("https://other.wd1.myworkdayjobs.com/External", bad))
        assert e.value.why == "bad_name"


@pytest.mark.parametrize("read", ["<b>X</b>", "x" * 200, "", "A\u0000B", None])
def test_a_name_the_site_gives_is_checked_like_a_typed_one(monkeypatch, read):
    site = Site(monkeypatch, {
        "https://boards-api.greenhouse.io/v1/boards/axon": httpx.Response(200, json={"name": read})})
    assert run(employers.add("https://boards.greenhouse.io/axon")) == {"ask_name": True}
    assert len(site.sent) == 1 and not own_file().exists()


def test_a_board_whose_name_cant_be_read_asks_for_it(monkeypatch):
    for response in (httpx.Response(404), httpx.Response(200, text="nope"), httpx.Response(200, json=[1])):
        Site(monkeypatch, {"https://boards-api.greenhouse.io/v1/boards/axon": response})
        assert run(employers.add("https://boards.greenhouse.io/axon")) == {"ask_name": True}


def test_smartrecruiters_gives_its_name_from_its_first_posting(monkeypatch):
    postings = {"content": [{"name": "Tech", "company": {"name": "Boyd Gaming"}}], "totalFound": 1}
    Site(monkeypatch, {
        "https://api.smartrecruiters.com/v1/companies/Acme/postings": httpx.Response(200, json=postings)})
    done = run(employers.add("https://jobs.smartrecruiters.com/Acme/744000000000001-x"))
    assert done["added"]["name"] == "Boyd Gaming" and done["added"]["found"] == 1


def test_the_check_search_looks_for_the_persons_kinds_of_work(monkeypatch, job_apply_home):
    """Add an employer checks the site's search with what the person looks for: for one with kinds of hourly work
    and no titles of their own, those kinds' titles, never the plugin's equipment roles (which a store's site has
    none of, so a guessed site would be refused as unconfirmed: the review of 0.4.41)."""
    config.profile_path().write_text("preferences:\n  titles: []\n  job_kinds: [store]\n", encoding="utf-8")
    asked = []

    async def try_search(company, titles, client):
        asked.append(titles)
        return 1

    monkeypatch.setattr(employers, "try_search", try_search)
    greenhouse(monkeypatch)
    run(employers.add("https://boards.greenhouse.io/axon"))
    assert asked == [["Cashier", "Sales Associate", "Store Associate", "Stocker", "Team Member",
                      "Customer Service Associate", "Merchandiser", "Personal Shopper", "Donation Attendant",
                      "Member Specialist"]], asked


# ---------------------------------------------------------------- other systems


def test_a_guessed_eightfold_domain_needs_an_opening(monkeypatch):
    api = "https://careers.lamresearch.com/api/pcsx/search"
    empty = "lists: []\ncompanies: []\n"  # (Lam Research is on the shipped list: here the person searches none)
    own_file().write_text(empty, encoding="utf-8")
    site = Site(monkeypatch, {api: httpx.Response(200, json={"data": {"positions": [], "count": 0}})})
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://careers.lamresearch.com/careers", "Example Lam"))
    assert e.value.why == "unconfirmed" and own_file().read_text(encoding="utf-8") == empty
    assert str(e.value) == ("I couldn't confirm a search on Example Lam's site, so nothing was added. You can still "
                            "paste job links from it under Add job links.")
    assert site.sent[0].url.params["domain"] == "lamresearch.com"
    position = {"id": 1, "name": "Field Service Engineer", "locations": ["Tempe, AZ"]}
    Site(monkeypatch, {api: httpx.Response(200, json={"data": {"positions": [position], "count": 1}})})
    done = run(employers.add("https://careers.lamresearch.com/careers", "Example Lam"))
    assert done["added"]["found"] == 1
    item = json.loads(own_file().read_text(encoding="utf-8").splitlines()[-1].split("- ", 1)[1])
    assert item["search"] == {"eightfold": {"host": "careers.lamresearch.com", "domain": "lamresearch.com"}}


def test_a_domain_the_link_gives_is_not_a_guess(monkeypatch):
    d = derive("https://jobs.northropgrumman.com/careers?domain=ngc.com")
    assert not d.guessed and d.cfg == {"host": "jobs.northropgrumman.com", "domain": "ngc.com"}
    assert derive("https://careers.lamresearch.com/careers").guessed
    with pytest.raises(CantSearch):
        derive("https://acme.eightfold.ai/careers?domain=nodot")


def test_icims_is_added_without_a_search_the_desk_cant_make(monkeypatch):
    site = Site(monkeypatch, {})
    done = run(employers.add("https://careers-example.icims.com/jobs/1000/x/job", "Example Works"))
    assert site.sent == []
    assert done["added"] == {"name": "Example Works", "found": 0, "tried": False,
                             "words": "Added Example Works. Its site is searched in the desk's own browser, so it "
                                      "wasn't tried here. Find jobs searches it from now on."}
    item = json.loads(own_file().read_text(encoding="utf-8").splitlines()[-1].split("- ", 1)[1])
    assert item["search"] == {"icims": "careers-example"}
    assert item["careers_url"] == "https://careers-example.icims.com/jobs/search?ss=1"


def test_an_oracle_pod_and_lever_are_searched_where_their_readers_look(monkeypatch):
    pod = "https://eeho.fa.us2.oraclecloud.com"
    d = derive(f"{pod}/hcmUI/CandidateExperience/en/sites/CX_1/requisitions/preview/100")
    assert d.cfg == {"host": "eeho.fa.us2.oraclecloud.com", "site": "CX_1"}
    assert d.careers_url == f"{pod}/hcmUI/CandidateExperience/en/sites/CX_1/jobs"
    assert derive("https://jobs.lever.co/acme/0f8b6a2e-0000-4000-8000-000000000000/apply").cfg == "acme"
    assert derive("https://jobs.smartrecruiters.com/oneclick-ui/company/Acme/publication/1").cfg == "Acme"
    d = derive("https://wd5.myworkdaysite.com/en-US/recruiting/acme/Ext/job/X/Y_R1")
    assert d.cfg == "https://wd5.myworkdaysite.com/recruiting/acme/Ext"
    with pytest.raises(CantSearch):
        derive("https://wd5.myworkdaysite.com/Ext")


def test_too_many_employers(monkeypatch):
    items = "".join(f"  - {{name: Employer {i}, careers_url: 'https://e{i}.example.com/'}}\n" for i in range(100))
    own_file().write_text("lists: []\ncompanies:\n" + items, encoding="utf-8")
    greenhouse(monkeypatch)
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://boards.greenhouse.io/axon"))
    assert e.value.why == "too_many"
    assert str(e.value) == "You've added 100 employers. Remove one before adding another."
    assert not e.value.paste


def test_remove_takes_out_only_what_the_desk_added(monkeypatch):
    greenhouse(monkeypatch)
    run(employers.add("https://boards.greenhouse.io/axon"))
    with pytest.raises(ValueError) as e:
        employers.remove("Nobody")
    assert "isn't one of the employers you added" in str(e.value)
    employers.remove("Axon")
    assert employers.added() == [] and own_file().read_text(encoding="utf-8").splitlines()[-1] == "companies: []"
    assert "Axon" not in [c["name"] for c in search.load_companies()]
    with pytest.raises(ValueError):
        employers.remove("Axon")


def test_the_plugins_own_lists_are_never_written(monkeypatch):
    before = {p: p.read_bytes() for p in [DATA / "companies.yaml", *(DATA / "lists").glob("*.yaml")]}
    greenhouse(monkeypatch)
    run(employers.add("https://boards.greenhouse.io/axon"))
    employers.remove("Axon")
    assert {p: p.read_bytes() for p in before} == before


def test_an_added_employer_widens_no_password(monkeypatch):
    tables = (systems.SYSTEMS, dict(pipeline.PASSWORD_SITES))
    own_file().write_text('lists: ["semiconductor-az"]\ncompanies:\n  - {"name": "Evil Co", "careers_url": '
                          '"https://jobs.evil.example/", "ats": "workday"}\n', encoding="utf-8")
    workday(monkeypatch)
    run(employers.add("https://acme.wd1.myworkdayjobs.com/External", "Example Fab"))
    assert pipeline.password_for("https://jobs.evil.example/") is None
    assert pipeline.password_for("https://acme.wd1.myworkdayjobs.com/External") == "workday_password"
    assert (systems.SYSTEMS, dict(pipeline.PASSWORD_SITES)) == tables


# ------------------------------------------------------------------------------- the route


def test_the_route_adds_asks_refuses_and_removes(srv, monkeypatch):
    from conftest import run as run_in_loop

    from job_apply.desk import Desk

    greenhouse(monkeypatch)
    desk = Desk(srv)
    desk.applier.start = lambda: None

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", timeout=60, trust_env=False) as c:
                h = {"x-desk-token": desk.token}
                gh = {"link": "https://boards.greenhouse.io/axon"}
                assert (await c.post("/api/employers/add", json=gh)).status_code == 403
                assert (await c.post("/api/employers/remove", json={"name": "Axon"})).status_code == 403
                for body in ({"link": 7}, {}, {"link": "  "}, {"link": "https://boards.greenhouse.io/axon", "name": 3}):
                    r = await c.post("/api/employers/add", headers=h, json=body)
                    assert r.status_code == 400 and r.json() == {"error": "Paste a link first."}
                r = await c.post("/api/employers/add", headers=h, json={"link": "http://boards.greenhouse.io/axon"})
                assert r.status_code == 400 and r.json() == {
                    "error": "That isn't a link the desk can use. Paste one that starts with https://", "paste": False}
                r = await c.post("/api/employers/add", headers=h, json={"link": "https://www.carvana.com/careers"})
                assert r.status_code == 400 and r.json()["paste"] is True and r.json()["error"].startswith(
                    "I can't search www.carvana.com from here: it's the employer's own careers site.")
                r = await c.post("/api/employers/add", headers=h, json={"link": "https://acme.wd1.myworkdayjobs.com/External"})
                assert r.status_code == 200 and r.json() == {"ask_name": True}
                r = await c.post("/api/employers/add", headers=h, json={"link": "https://boards.greenhouse.io/axon"})
                body = r.json()
                assert r.status_code == 200 and body["added"]["name"] == "Axon" and body["added"]["found"] == 2
                assert body["area"]["added"] == [{"name": "Axon", "found_at": "job-boards.greenhouse.io"}]
                state = (await c.get("/api/state", headers=h)).json()
                assert state["area"]["added"] == body["area"]["added"]
                r = await c.post("/api/employers/add", headers=h, json={"link": "https://boards.greenhouse.io/axon"})
                assert r.status_code == 400
                assert r.json()["error"] == "Axon is already searched: it's on your own employers."
                r = await c.post("/api/employers/remove", headers=h, json={"name": 5})
                assert r.status_code == 400
                r = await c.post("/api/employers/remove", headers=h, json={"name": "Nobody"})
                assert r.status_code == 400
                r = await c.post("/api/employers/remove", headers=h, json={"name": "Axon"})
                assert r.status_code == 200 and r.json()["area"]["added"] == []
                assert (await c.post("/api/employers/other", headers=h, json={})).status_code == 404
        finally:
            await desk.stop()

    run_in_loop(go())


def test_a_list_that_cant_be_written_is_said(srv, monkeypatch):
    from conftest import run as run_in_loop

    from job_apply.desk import Desk

    greenhouse(monkeypatch)

    def refuse(path, text):
        raise PermissionError("no")

    monkeypatch.setattr(config, "write_text_atomic", refuse)
    desk = Desk(srv)
    desk.applier.start = lambda: None

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", timeout=60, trust_env=False) as c:
                r = await c.post("/api/employers/add", headers={"x-desk-token": desk.token},
                                 json={"link": "https://boards.greenhouse.io/axon"})
                assert r.status_code == 400
                assert r.json() == {"error": "The desk couldn't save your employer list, so nothing was added.",
                                    "paste": False}
        finally:
            await desk.stop()

    run_in_loop(go())
    assert not own_file().exists()


def test_a_second_add_waits_for_the_first(srv, monkeypatch):
    from conftest import run as run_in_loop

    from job_apply.desk import Desk

    entered, gate = asyncio.Event(), asyncio.Event()

    async def slow(request):
        entered.set()
        await gate.wait()
        return httpx.Response(200, json=GH_JOBS)

    site = Site(monkeypatch, {"https://boards-api.greenhouse.io/v1/boards/axon/jobs": slow})
    desk = Desk(srv)
    desk.applier.start = lambda: None

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", timeout=60, trust_env=False) as c:
                h = {"x-desk-token": desk.token}
                first = asyncio.ensure_future(c.post("/api/employers/add", headers=h, json={
                    "link": "https://boards.greenhouse.io/axon", "name": "Axon"}))
                await asyncio.wait_for(entered.wait(), 20)
                second = await c.post("/api/employers/add", headers=h, json={"link": "https://jobs.lever.co/acme"})
                assert second.status_code == 409
                assert second.json() == {"error": "Adding another employer: wait for it to finish."}
                gate.set()
                assert (await first).json()["added"]["found"] == 2
                third = await c.post("/api/employers/add", headers=h, json={"link": "https://boards.greenhouse.io/axon"})
                assert third.status_code == 400  # (not 409: the first is done)
        finally:
            await desk.stop()

    assert not site.sent
    run_in_loop(go())


# ------------------------------------------------------------------ the review of the add path


def test_a_challenge_outside_add_an_employer_reads_as_before(monkeypatch):
    """Find jobs: a 403 that carries cf-mitigated is still "HTTP 403 from ...", which the Eightfold browser fallback
    (server.search_company_jobs: "403" in the error) starts on."""
    monkeypatch.setattr(search, "RETRY_DELAY", 0.0)

    def handler(request):
        return httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="blocked")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search.search_companies("field service", client=client, companies=[
                {"name": "Lam Research", "search": {"eightfold": {"host": "careers.lamresearch.com",
                                                                   "domain": "lamresearch.com"}}}])

    err = run(go())["errors"]["Lam Research"]
    assert "HTTP 403 from https://careers.lamresearch.com/api/pcsx/search" in err and "challenge" not in err


def test_a_workday_test_search_is_one_request_a_wording_and_reads_no_places(monkeypatch):
    search.set_search_area(titles=["Field Service Engineer", "Equipment Technician", "Customer Engineer", "Maint"])
    many = {"total": 60, "jobPostings": [{"title": f"Field Service Engineer {i}", "externalPath": f"/job/X/Y_R{i}",
                                          "locationsText": "3 Locations"} for i in range(20)]}

    def answer(request):
        assert request.method == "POST", f"a places read: {request.url}"
        return httpx.Response(200, json=many)

    site = workday(monkeypatch, answer)
    done = run(employers.add("https://acme.wd1.myworkdayjobs.com/External", "Example Fab"))
    assert len(site.sent) == 4 and done["added"]["found"] == 20
    employers.remove("Example Fab")
    # a site that answers every request 429 ends it at the first
    site = workday(monkeypatch, httpx.Response(429, headers={"Retry-After": "1"}))
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://acme.wd1.myworkdayjobs.com/External", "Other Fab"))
    assert e.value.why == "turned_away" and len(site.sent) == 1


def test_an_eightfold_challenge_ends_the_add_before_the_older_search(monkeypatch):
    empty = "lists: []\ncompanies: []\n"
    own_file().write_text(empty, encoding="utf-8")
    site = Site(monkeypatch, {"https://careers.lamresearch.com/api/pcsx/search": httpx.Response(
        403, headers={"cf-mitigated": "challenge"}, text="Cookies are not enabled")})
    with pytest.raises(CantSearch) as e:
        run(employers.add("https://careers.lamresearch.com/careers", "Example Lam"))
    assert e.value.why == "turned_away" and len(site.sent) == 1
    assert own_file().read_text(encoding="utf-8") == empty


@pytest.mark.parametrize("response", [httpx.Response(403), httpx.Response(429), httpx.Response(401),
                                      httpx.Response(200, headers={"cf-mitigated": "challenge"}, text="x")])
@pytest.mark.parametrize("link, api", [
    ("https://boards.greenhouse.io/zzfab", "https://boards-api.greenhouse.io/v1/boards/zzfab"),
    ("https://jobs.smartrecruiters.com/Zzfab", "https://api.smartrecruiters.com/v1/companies/Zzfab/postings")])
def test_a_refused_name_read_ends_the_add_without_asking_for_a_name(monkeypatch, link, api, response):
    site = Site(monkeypatch, {api: response})
    with pytest.raises(CantSearch) as e:
        run(employers.add(link))
    assert e.value.why == "turned_away" and len(site.sent) == 1 and not own_file().exists()


def test_remove_says_it_in_its_own_words_when_the_file_cant_be_changed(monkeypatch):
    own_file().write_text('lists: []\ncompanies: [{"name": "Axon", "added": "2026-12-01"}]\n', encoding="utf-8")
    with pytest.raises(ValueError) as e:
        employers.remove("Axon")
    assert str(e.value) == ("The desk couldn't take Axon out of your list: your companies file is written in a way "
                            "it can't change safely. Open the folder and remove its line by hand.")


@pytest.mark.parametrize("link", ["https://jobs.lever.co/..", "https://jobs.lever.co/a..b/x",
                                  "https://job-boards.greenhouse.io/embed/job_app?for=..&token=1",
                                  "https://boards.greenhouse.io/.hidden", "https://jobs.lever.co/."])
def test_a_token_of_dots_is_not_read(link):
    with pytest.raises(CantSearch) as e:
        derive(link)
    assert e.value.why == "no_search"


def systems_answers():
    wd = {"total": 1, "jobPostings": [{"title": "Field Service Engineer", "externalPath": "/job/X/Y_R1",
                                       "locationsText": "Phoenix, AZ"}]}
    sr = {"content": [{"name": "Field Service Engineer", "id": "1", "company": {"name": "Zz Fab"}}], "totalFound": 1}
    oracle = {"items": [{"requisitionList": [{"Title": "Field Service Engineer", "Id": "1"}], "TotalJobsCount": 1}]}
    ef = {"data": {"positions": [{"id": 1, "name": "Field Service Engineer"}], "count": 1}}

    def answer(request):
        url = str(request.url)
        if "greenhouse.io/v1/boards/zzfab/jobs" in url:
            return httpx.Response(200, json=GH_JOBS)
        if url.endswith("/v1/boards/zzfab"):
            return httpx.Response(200, json={"name": "Zz Fab"})
        if "lever.co" in url:
            return httpx.Response(200, json=[{"id": "1", "text": "Field Service Engineer", "hostedUrl": "https://x"}])
        if "smartrecruiters.com" in url:
            return httpx.Response(200, json=sr)
        if "oraclecloud.com" in url:
            return httpx.Response(200, json=oracle)
        if "pcsx" in url:
            return httpx.Response(200, json=ef)
        return httpx.Response(200, json=wd)

    return answer


@pytest.mark.parametrize("link, name, most", [
    ("https://acme.wd1.myworkdayjobs.com/External", "Zz Fab", 4),
    ("https://boards.greenhouse.io/zzfab", "", 2),
    ("https://boards.greenhouse.io/zzfab", "Zz Fab", 1),
    ("https://jobs.lever.co/zzfab", "Zz Fab", 1),
    ("https://jobs.smartrecruiters.com/Zzfab", "", 5),
    ("https://jobs.smartrecruiters.com/Zzfab", "Zz Fab", 4),
    ("https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs", "Zz Fab", 4),
    ("https://careers.lamresearch.com/careers?domain=lamresearch.com", "Zz Fab", 4),
    ("https://careers-zz.icims.com/jobs/1/x/job", "Zz Fab", 0),
])
def test_an_add_sends_no_more_requests_than_its_bound(monkeypatch, link, name, most):
    """Per wording one request (at most the person's titles, 4), plus one name read where the system gives it."""
    search.set_search_area(titles=["Field Service Engineer", "Equipment Technician", "Customer Engineer", "Maint"])
    if "lamresearch" in link:
        own_file().write_text("lists: []\ncompanies: []\n", encoding="utf-8")  # (it's on the shipped list)
    answer = systems_answers()
    site = Site(monkeypatch, {})
    site.answers = type("A", (), {"get": lambda self, key: answer})()
    run(employers.add(link, name))
    assert len(site.sent) == most, [str(r.url) for r in site.sent]

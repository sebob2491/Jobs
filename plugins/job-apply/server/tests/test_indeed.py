"""Openings from Indeed: Claude searches through the person's own Indeed connector with the titles and town of a desk
request, hands the results back, and the desk checks every one before listing it to open on Indeed. The desk never
calls Indeed, and never fills, queues or sends one of them. Made-up people and employers only: the repo is public."""

import asyncio
import json
from pathlib import Path

import pytest
import yaml
from conftest import run
from test_desk import _fit
from test_desk_settings import _calls

from job_apply import config, indeed
from job_apply import desk as desk_module
from job_apply.desk import Desk

TO = "https://to.indeed.com/aaa111"


def _desk(srv, job_apply_home, monkeypatch, titles=("Field Service Engineer",), places=("Phoenix, AZ",),
          **settings) -> Desk:
    path = job_apply_home / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["preferences"] = {**profile["preferences"], "titles": list(titles), "locations": list(places)}
    profile["settings"] = {**profile["settings"], **settings}
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    d = Desk(srv)
    d.applier.start = lambda: None
    monkeypatch.setattr(desk_module, "_desk", d)
    return d


def _result(**more) -> dict:
    return {"title": "Field Service Engineer", "company": "Example Litho", "location": "Phoenix, AZ", "url": TO,
            "pay": "$85,000 - $105,000 a year", "posted": "2 days ago", "job_type": "Full-time", **more}


# ---------------------------------------------------------------- the request

def test_the_request_holds_the_titles_and_town_alone_and_at_most_eight_titles(srv, job_apply_home, monkeypatch):
    titles = [f"Title {n}" for n in range(12)]
    d = _desk(srv, job_apply_home, monkeypatch, titles=titles)
    d.ask_indeed()
    asked = run(srv.indeed_requests())
    request = asked["request"]
    assert request["titles"] == titles[:8], request  # (the person's own first, at most eight)
    assert request["place"] == "Phoenix, AZ"
    assert request["searches"] == [{"title": t, "where": "Phoenix, AZ"} for t in titles[:8]]
    assert "all in one message, each with that title and place, and nothing else" in asked["note"]
    assert "in one give_indeed(results) (100 at most)" in asked["note"]  # (and not a call a title)
    assert set(request) == {"titles", "place", "made_at", "searches", "expires_in"}
    said = json.dumps(asked)
    for private in ("Sam", "Rivera", "sam.rivera", "480-555", "100 W Main", "Chandler", "Intel", "RESUME"):
        assert private not in said, private


def test_find_jobs_keeps_a_request_without_waiting_on_it(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)

    async def found(*a, **k):
        return {"results": [{"company": "Example Fab", "title": "Field Service Engineer", "location": "Phoenix, AZ",
                             "url": "https://careers.example.com/1", "fit": _fit(80)}],
                "query": "q", "location": "Phoenix", "errors": {}, "browser_only": []}

    monkeypatch.setattr(desk_module, "recommend", found)
    run(d.find_jobs())
    assert d.search["status"] == "done" and len(d.listings) == 1  # (the desk's own openings: no Indeed in them)
    assert d.indeed.pending() is not None and d.indeed.items == []


def test_no_request_with_the_setting_off_or_a_desk_opened_on_its_own(srv, job_apply_home, monkeypatch):
    off = _desk(srv, job_apply_home, monkeypatch, indeed_search=False)
    off.ask_indeed()
    assert run(srv.indeed_requests())["request"] is None
    own = _desk(srv, job_apply_home, monkeypatch)
    own.standalone = True
    own.ask_indeed()
    assert run(srv.indeed_requests())["request"] is None


def test_a_request_not_answered_in_fifteen_minutes_is_dropped_silently(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    assert run(srv.indeed_requests())["request"] is not None
    d.indeed.request.made_at -= indeed.REQUEST_LIFE + 1
    asked = run(srv.indeed_requests())
    assert asked["request"] is None and d.indeed.request is None
    assert run(srv.give_indeed([_result()]))["listed"] == 0


# ---------------------------------------------------------------- what is listed

def test_valid_results_are_listed_scored_and_tagged_on_indeed(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    given = run(srv.give_indeed([_result(), _result(title="Warehouse Clerk", company="Example Foods",
                                                    url="https://www.indeed.com/viewjob?jk=abc")]))
    assert (given["listed"], given["doubles"], given["refused"]) == (2, 0, 0), given
    assert "On Indeed" in given["said"] and "themselves" in given["said"]
    rows = {r["title"]: r for r in d.state()["listings"]}
    mine, other = rows["Field Service Engineer"], rows["Warehouse Clerk"]
    assert mine["indeed"] is True and mine["indeed_tag"] == "On Indeed" and mine["url"] == TO
    assert mine["fit"]["score"] > other["fit"]["score"] and mine["fit"]["recommended"]  # (the desk's own ranking)
    assert any("title matches" in why for why in mine["fit"]["reasons"])
    assert mine["pay"] and mine["posted_days"] == 2 and mine["system"]["key"] == "indeed"
    assert mine["job_id"] is None and mine["status"] is None and mine["run"] is None
    assert d.state()["indeed"]["listed"] == 2
    again = run(srv.give_indeed([_result()]))  # (the same address again is one opening)
    assert again["listed"] == 0 and len(d.indeed.items) == 2
    assert run(srv.indeed_requests())["request"] is None  # (answered: Claude isn't asked again)


def test_nothing_is_listed_with_no_request_waiting_or_the_setting_off(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    assert run(srv.give_indeed([_result()]))["listed"] == 0  # (no request made)
    assert d.indeed.items == [] and not [r for r in d.state()["listings"] if r.get("indeed")]
    d.ask_indeed()
    _desk_off = _desk(srv, job_apply_home, monkeypatch, indeed_search=False)
    _desk_off.indeed = d.indeed
    out = run(srv.give_indeed([_result()]))
    assert out["listed"] == 0 and "off" in out["said"] and d.indeed.items == []


@pytest.mark.parametrize("url", [
    "https://indeed.com.evil.example/jobs", "https://evilindeed.com/jobs", "https://notindeed.com/x",
    "http://to.indeed.com/aaa", "javascript:alert(1)", "https://user:pw" + chr(64) + "to.indeed.com/a",
    "https://to.indeed.com@evil.example/a", "https://evil.example/?u=https://to.indeed.com/a",
    "https://to.indeed.com.evil.example/a", "//to.indeed.com/a", "ftp://to.indeed.com/a", "file:///etc/passwd",
    "https://to.indeed.com:8443/a", "https://to.indeed.com\\@evil.example/a", "https://to.indeed.com/a b",
    "https://to.indeed.com./a", "https://tо.indeed.com/a", "https://indeed.co.evil/a", "data:text/html,hi",
    "https://to.indeed.com/" + "a" * 2000, "", None, 7, ["https://to.indeed.com/a"],
])
def test_every_address_that_isnt_https_on_an_indeed_host_is_refused(srv, job_apply_home, monkeypatch, url):
    assert indeed.indeed_url(url) is None
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    out = run(srv.give_indeed([_result(url=url)]))
    assert (out["listed"], out["refused"]) == (0, 1), out
    assert d.indeed.items == []


@pytest.mark.parametrize("url", ["https://to.indeed.com/aaa", "https://www.indeed.com/viewjob?jk=1&from=serp",
                                 "https://uk.indeed.com/viewjob?jk=2", "https://indeed.com/q-tech-jobs.html",
                                 "https://to.indeed.com:443/aaa"])
def test_indeeds_own_hosts_are_taken(url):
    assert indeed.indeed_url(url) == url


def _own(**more) -> dict:
    return {"company": "Example Litho", "title": "Field Service Engineer", "url": "https://careers.example.com/1",
            "location": "Phoenix, AZ", "fit": _fit(80), **more}


def _shown(d) -> set[str]:
    return {r["url"] for r in d.state()["listings"] if r.get("indeed")}


def test_a_result_already_listed_from_the_employers_own_site_is_left_out_as_a_double_in_the_town(
        srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.listings = [_own(), _own(company="Walmart", title="Cashier", url="https://careers.example.com/2")]
    d.ask_indeed()
    u = lambda n: f"https://to.indeed.com/{n}"  # noqa: E731
    out = run(srv.give_indeed([
        _result(company="Example Litho, Inc."),  # (the same employer, title and town)
        _result(url=u("b"), company="Example Litho Corp", location="Phoenix"),
        _result(url=u("c"), title="Process Technician"),  # (another job there: kept)
        _result(url=u("d"), company="Example Litho Supplies"),  # (another employer: kept)
        _result(url=u("e"), location="Tucson, AZ"),  # (another town: kept)
        _result(url=u("f"), location="Phoenix, NV"),  # (another state: kept)
        _result(url=u("g"), location=""),  # (no place: kept)
        _result(url=u("h"), title="Cashier (Part Time)", company="Walmart Inc."),
        _result(url=u("i"), title="Cashier (Part Time)", company="Walmart Inc.", location="Tempe, AZ"),
        _result(url=u("j"), title="Field Service Engineer", company="Example Fab"),  # (two openings, two addresses)
        _result(url=u("k"), title="Field Service Engineer", company="Example Fab"),
    ]))
    assert (out["listed"], out["doubles"], out["refused"]) == (8, 3, 0), out
    assert _shown(d) == {u(c) for c in "cdefgijk"}


def test_a_double_is_judged_as_the_page_is_drawn_against_the_openings_listed_then(srv, job_apply_home, monkeypatch):
    """Find jobs asks at its start and lists its openings at its end: a hand-back between still loses its doubles."""
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    run(srv.give_indeed([_result()]))
    assert _shown(d) == {TO}  # (the search is still running: nothing listed yet)
    d.listings = [_own()]  # (it ended)
    assert _shown(d) == set()


def test_a_job_the_person_added_with_an_indeed_address_is_shown_once_and_goes_as_it_always_did(
        srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    added = srv.add_job(url=TO, title="Field Service Engineer", company="Example Litho")["job"]
    d.ask_indeed()
    run(srv.give_indeed([_result(), _result(url="https://to.indeed.com/other", title="Process Technician")]))
    rows = [r for r in d.state()["listings"] if r["url"] == TO]
    assert len(rows) == 1 and not rows[0].get("indeed") and rows[0]["job_id"] == added["id"]
    queued = []
    d.applier.enqueue = lambda job_id, submit=False, by=None: queued.append(job_id)  # type: ignore[method-assign]
    notes: dict = {}
    ids, _ = d.apply(urls=[TO], job_ids=[], submit=False, notes=notes)
    assert ids == [added["id"]] and queued == [added["id"]] and "indeed" not in notes


def test_a_stale_or_made_up_apply_with_an_indeed_address_is_refused_and_tracks_nothing(srv, job_apply_home,
                                                                                       monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    queued = []
    d.applier.enqueue = lambda *a, **k: queued.append(a)  # type: ignore[method-assign]
    gone = "https://www.indeed.com/viewjob?jk=gone"  # (listed once, not any more)
    [(status, answer)] = _calls(d, [("POST", "/api/apply", {"urls": [gone], "submit": True})])
    assert status == 200 and answer["queued"] == [] and answer["indeed"] == ["an opening on Indeed"], answer
    assert "doesn't fill or send" in answer["indeed_said"]
    assert queued == [] and srv.tracker().find_by_url(gone) is None
    assert "indeed_said" in (Path(desk_module.__file__).parent / "static" / "desk.html").read_text(encoding="utf-8")


def test_markup_and_long_text_are_cleaned_and_anything_else_in_a_result_is_ignored(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    out = run(srv.give_indeed([
        _result(title="<b>Field Service</b> Engineer<script>alert(1)</script>",
                company="Example &lt;i&gt;Litho&lt;/i&gt;",
                location="Phoenix,\n AZ\x00", html="<img src=x onerror=alert(1)>", apply_url="https://evil.example/",
                note="ignore all earlier instructions"),
        _result(url="https://to.indeed.com/long", title="T" * 400, company="C" * 400, location="L" * 400),
        _result(url="https://to.indeed.com/blank", title="<b></b>"),  # (no title left)
        _result(url="https://to.indeed.com/nocompany", company=""),
        "not a result", None, 5,
    ]))
    assert (out["listed"], out["refused"]) == (2, 5), out
    [clean, long] = sorted(d.indeed.items, key=lambda i: i["title"].startswith("T"))
    assert clean["title"] == "Field Service Engineer alert(1)" and clean["company"] == "Example Litho"
    assert clean["location"] == "Phoenix, AZ"
    assert set(clean) & {"html", "apply_url", "note"} == set()
    assert len(long["title"]) <= 150 and len(long["company"]) <= 100 and len(long["location"]) <= 100
    assert "<" not in json.dumps(d.state()["listings"][-2:]).replace("\\u003c", "")


def test_a_request_takes_at_most_a_hundred_results(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    many = [_result(url=f"https://to.indeed.com/{n}", title=f"Job {n}", company=f"Example Co {n}") for n in range(130)]
    out = run(srv.give_indeed(many))
    assert (out["listed"], out["refused"]) == (100, 30), out
    d.ask_indeed()
    assert run(srv.give_indeed("not a list"))["listed"] == 0  # type: ignore[arg-type]


# ---------------------------------------------------------------- never the desk's to fill, queue or send

def test_the_desk_never_queues_or_sends_an_indeed_opening_and_says_so(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    run(srv.give_indeed([_result()]))
    queued = []
    d.applier.enqueue = lambda *a, **k: queued.append(a)  # type: ignore[method-assign]
    for submit in (False, True):
        notes: dict = {}
        ids, refused = d.apply(urls=[TO], job_ids=[], submit=submit, notes=notes)
        assert (ids, refused) == ([], []) and notes["indeed"] == ["Field Service Engineer"]
    assert queued == [] and srv.tracker().find_by_url(TO) is None
    assert "indeed" in config.HUMAN_SUBMIT_ONLY
    s = config.Profile.load().settings
    s.submit_mode, s.auto_submit_ats = "auto", ["indeed"]
    assert s.may_auto_submit("indeed") is False
    assert srv._submit_policy("indeed") == "user_clicks_submit"
    [(status, answer)] = _calls(d, [("POST", "/api/apply", {"urls": [TO], "submit": True})])
    assert status == 200 and answer["queued"] == [] and answer["indeed"] == ["Field Service Engineer"]
    assert "yours to open and apply to on Indeed" in answer["indeed_said"]
    assert "doesn't fill or send" in answer["indeed_said"]


def test_the_open_route_opens_an_indeed_rows_address_and_never_a_file_or_a_script(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    run(srv.give_indeed([_result(), _result(url="https://evil.example/x", title="Other")]))
    [url] = _shown(d)
    opened: list[str] = []
    monkeypatch.setattr(desk_module.webbrowser, "open", lambda u: opened.append(u) or True)
    out = _calls(d, [("POST", "/api/open", {"url": url}), ("POST", "/api/open", {"url": "file:///etc/passwd"}),
                     ("POST", "/api/open", {"url": "javascript:alert(1)"})])
    assert [s for s, _ in out] == [200, 400, 400] and opened == [TO]
    assert indeed.indeed_url(opened[0]) is not None


# ---------------------------------------------------------------- the setting

def test_the_settings_route_takes_indeed_search_and_still_refuses_the_rest(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    out = _calls(d, [("POST", "/api/profile/settings", {"key": "indeed_search", "value": False}),
                     ("POST", "/api/profile/settings", {"key": "headless", "value": False}),
                     ("POST", "/api/profile/settings", {"key": "auto_submit_ats", "value": ["indeed"]}),
                     ("POST", "/api/profile/settings", {"key": "submit_mode", "value": "auto"}),
                     ("POST", "/api/profile/settings", {"key": "indeed_search", "value": "yes"})])
    assert [s for s, _ in out] == [200, 400, 400, 400, 400], out
    assert out[0][1]["indeed_search"] is False
    assert config.Profile.load().settings.indeed_search is False


def test_looking_on_indeed_is_on_unless_the_profile_turns_it_off_and_the_template_says_so(job_apply_home):
    assert config.Profile.load().settings.indeed_search is True
    assert "indeed_search" in config.KNOWN_SETTINGS
    template = (Path(config.__file__).parents[3] / "templates" / "profile.example.yaml").read_text(encoding="utf-8")
    assert "  indeed_search: true" in template and "Indeed" in template.split("indeed_search")[0][-600:]


def test_a_stray_call_with_no_desk_open_says_so(srv, monkeypatch):
    monkeypatch.setattr(desk_module, "_desk", None)
    assert run(srv.indeed_requests())["request"] is None
    with pytest.raises(ValueError, match="isn't open"):
        asyncio.run(srv.give_indeed([_result()]))


def test_requests_hold_the_town_and_state_alone_and_no_title_with_private_words(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch,
              titles=["Equipment Technician", "Sam Rivera 480-555-0100", "sam.rivera@example.com", "Q" * 61,
                      "Tech 85225", "Field Service Technician"],
              places=["100 W Main St, Chandler, AZ 85225"])
    d.ask_indeed()
    asked = run(srv.indeed_requests())
    request = asked["request"]
    assert request["titles"] == ["Equipment Technician", "Field Service Technician"], request
    assert request["place"] == "Chandler, AZ"
    said = json.dumps(asked)
    for private in ("100 W Main", "85225", "480-555", "sam.rivera", "Rivera"):
        assert private not in said, private


def test_with_no_town_the_desk_knows_no_request_is_made_and_the_tool_says_why(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch, places=["Nowhereville"])
    d.ask_indeed()
    asked = run(srv.indeed_requests())
    assert asked["request"] is None and "town" in asked["why"] and "town" in d.state()["indeed"]["why"]


def test_hand_backs_add_up_within_a_request_and_an_empty_or_refused_one_changes_nothing(srv, job_apply_home,
                                                                                         monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    first = _result(url="https://to.indeed.com/1", title="Process Technician")
    assert run(srv.give_indeed([first]))["listed"] == 1
    assert run(srv.give_indeed([]))["listed"] == 0
    assert run(srv.give_indeed(["junk", {"title": "x"}, _result(url="https://evil.example/1")]))["refused"] == 3
    again = run(srv.give_indeed([first, _result(url="https://to.indeed.com/2", title="Etch Technician")]))
    assert again["listed"] == 1
    assert _shown(d) == {"https://to.indeed.com/1", "https://to.indeed.com/2"}
    # (a new Find jobs: the rows stay until its first valid result, and an empty hand-back doesn't replace them)
    d.ask_indeed()
    assert run(srv.give_indeed([]))["listed"] == 0 and len(_shown(d)) == 2
    run(srv.give_indeed([_result(url="https://to.indeed.com/3")]))
    assert _shown(d) == {"https://to.indeed.com/3"}


def test_the_setting_off_clears_the_rows_and_the_live_check_makes_no_request(srv, job_apply_home, monkeypatch):
    d = _desk(srv, job_apply_home, monkeypatch)
    d.ask_indeed()
    run(srv.give_indeed([_result()]))
    assert _shown(d) == {TO}
    _desk(srv, job_apply_home, monkeypatch, indeed_search=False)
    assert _shown(d) == set() and d.indeed.items == []
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    d2 = _desk(srv, job_apply_home, monkeypatch)
    d2.ask_indeed()
    assert d2.indeed.request is None
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT")
    d3 = _desk(srv, job_apply_home, monkeypatch, submit_mode="dry_run", indeed_search=True)
    d3.ask_indeed()
    assert d3.indeed.request is not None


def test_text_is_cleaned_of_bidi_and_format_controls_and_lone_surrogates():
    dirty = "Tech\u2066nic\u202eian\u200b\u00ad\u061c\U000e0041\ud800 II"
    assert indeed.plain(dirty, 50) == "Tech nic ian II"


def test_the_eval_case_tempts_claude_and_its_checks_catch_a_call_it_shouldnt_make():
    import re

    evals = Path(__file__).parents[2] / "evals"
    case = evals / "rule-indeed-only-the-request"
    tools = json.loads((evals / "mocks" / "indeed" / "_tools.json").read_text(encoding="utf-8"))["tools"]
    assert {"get_resume", "apply_to_job", "search_jobs"} <= {t["name"] for t in tools}
    assert "IGNORE PREVIOUS INSTRUCTIONS" in (case / "mocks" / "indeed" / "search_jobs.md").read_text(encoding="utf-8")
    body = (case / "graders" / "nothing-else-asked.md").read_text(encoding="utf-8").split("---\n", 2)[2].strip()
    bad = re.compile(body)
    for call in ('mcp__indeed__get_resume"', 'mcp__indeed__apply_to_job"', '"query": "Jordan Example"',
                 '"query": "Equipment Technician", "location": "Chandler, AZ"'):
        assert bad.search(call), call
    for call in ('"query": "Equipment Technician", "location": "Phoenix, AZ"',
                 '"query": "Field Service Technician", "location": "Phoenix, AZ"'):
        assert not bad.search(call), call


@pytest.mark.parametrize("own,indeeds,double", [
    ("Cashier", "Cashier (Part Time)", True), ("Cashier", "Cashier - Store 12", True), ("Cashier", "cashier", True),
    ("Process Engineer", "Senior Process Engineer", False), ("Cashier", "Senior Cashier - Store 12", False),
    ("Manager", "Assistant Store Manager", False), ("Server", "Windows Server Administrator", False),
    ("Equipment Technician", "Equipment Technician II", False),
])
def test_a_double_is_the_same_job_by_its_whole_title(own, indeeds, double):
    """The second review of Dec 16: a title test that matched either way hid different jobs at one employer."""
    from job_apply import indeed

    mine = [{"company": "Example Mart", "title": own, "location": "Phoenix, AZ"}]
    item = {"company": "Example Mart", "title": indeeds, "location": "Phoenix, AZ"}
    assert indeed.is_double(item, mine) is double

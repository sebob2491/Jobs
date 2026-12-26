"""picks.py: the page's filters and "Select recommended" held to each other in a real page, what autopilot takes of
the recommended and why it leaves the rest, and the titles the desk adds for a kind of hourly work on a lead's job."""

import copy
import json
import random
from pathlib import Path

import pytest
from conftest import browser_available, open_desk, person_browser, run

from job_apply import picks
from job_apply.desk import Desk
from job_apply.search import hourly_titles, target_hit

DESK_FIXTURES = Path(__file__).parent / "fixtures" / "desk"
STATES = ("openings", "notes", "ready", "stops", "chain")


def _row(n: int, **said) -> dict:
    """A made-up recommended opening nothing filters out; `said` replaces what a test is about."""
    row = {"url": f"https://careers.example.com/job/{n}", "title": f"Stocker {n}", "company": f"Example {n}",
           "ats": "workday", "system": {"key": "workday", "name": "Workday"}, "handled": False, "run": None,
           "status": None, "job_id": None, "desk_saved": False, "posted_days": 3,
           "pay": {"sure": True, "top": 60000}, "miles": {"miles": 5.0, "sure": True},
           "workplace": {"value": "onsite", "sure": True}, "job_types": {"types": ["full_time"]},
           "fit": {"score": 80, "recommended": True, "facts": {"read": True, "level": ""}}}
    row.update(said)
    return row


def _facts(**said) -> dict:
    return {"score": 80, "recommended": True, "facts": {"read": True, "level": "", **said}}


def _made_up() -> list[dict]:
    """Rows for each filter: one that passes it, one that fails it and one that doesn't say; then the rest of what
    "Select recommended" looks at (status, run, the same job at several places, order)."""
    said: list[dict] = [
        {}, {"handled": True}, {"added": True, "handled": False}, {"added": True, "handled": True},
        {"job_id": 1, "status": "saved"}, {"job_id": 2, "status": "saved", "desk_saved": True},
        {"job_id": 3, "status": "skipped"}, {"job_id": 4, "status": "applied"}, {"job_id": 5, "status": "in_progress"},
        {"pay": {"sure": True, "top": 30000}}, {"pay": {"sure": False, "top": 30000}}, {"pay": None},
        {"pay": {"sure": True, "top": None}},
        {"posted_days": 10}, {"posted_days": 40}, {"posted_days": None},
        {"miles": {"miles": 80.0, "sure": True}}, {"miles": {"miles": 80.0, "sure": False}}, {"miles": None},
        {"miles": {"miles": 80.0, "sure": True}, "workplace": {"value": "remote", "sure": False}},
        {"workplace": {"value": "remote", "sure": True}}, {"workplace": {"value": "hybrid", "sure": True}},
        {"workplace": None}, {"workplace": {"value": "remote", "sure": False}},
        {"job_types": {"types": ["part_time"]}}, {"job_types": {"types": ["contract"]}},
        {"job_types": {"types": ["full_time", "internship"]}}, {"job_types": None},
        {"system": {"key": "greenhouse"}, "ats": "greenhouse"}, {"system": None},
        {"fit": _facts(clearance=True, clearance_sure=True)},
        {"fit": _facts(clearance_later=True, clearance_sure=True)},
        {"fit": _facts(clearance=True, clearance_sure=False)}, {"fit": _facts(clearance=False, clearance_sure=True)},
        {"fit": _facts(degree="bachelor", degree_sure=True)}, {"fit": _facts(degree="associate", degree_sure=True)},
        {"fit": _facts(degree="high_school", degree_sure=True)}, {"fit": _facts(degree="bachelor", degree_sure=False)},
        {"fit": _facts(degree="bachelor", degree_sure=True, degree_or_equivalent=True)},
        {"fit": _facts(shift="other", shift_sure=True)}, {"fit": _facts(shift="day", shift_sure=True)},
        {"fit": _facts(shift="other", shift_sure=False)},
        {"fit": _facts(travel=50, travel_sure=True)}, {"fit": _facts(travel=25, travel_sure=True)},
        {"fit": _facts(travel=None, travel_sure=True)},
        {"fit": _facts(level="senior")}, {"fit": _facts(level="mid")}, {"fit": _facts(level="entry")},
        {"fit": {"score": 80, "recommended": True}},
        {"company": "  Acme   Hardware "}, {"company": "Other Stores"}, {"company": ""}, {"company": None},
        {"fit": {"score": 90, "recommended": False, "facts": {"read": True}}}, {"fit": None},
        {"indeed": True}, {"not_interested": {"reason": "job"}},
        {"run": {"status": "queued"}, "company": "Busy Co"}, {"company": "Busy Co"},
        {"run": {"status": "submitted"}, "status": "applied", "job_id": 6},
        {"run": {"status": "failed"}, "job_id": 7, "status": "in_progress"},
        {"fit": {"score": 70, "rank": 95, "recommended": True}}, {"fit": {"score": 99, "rank": None,
                                                                          "recommended": True}},
        {"fit": {"score": 80, "recommended": True}}, {"fit": {"score": 80, "recommended": True}},
        {"company": "Twice Co"}, {"company": "twice co"},
        # (on each filter's line)
        {"pay": {"sure": True, "top": 50000}}, {"posted_days": 7}, {"miles": {"miles": 25.0, "sure": True}},
    ]
    rows = [_row(n, **s) for n, s in enumerate(said)]

    def store(key: str, places: list[dict]) -> None:
        for place, more in enumerate(places):
            rows.append(_row(len(rows), company=f"Chain {key}",
                             same_job={"key": key, "place": place, "of": len(places), "sent": 0, "sent_today": False,
                                       **more.pop("job", {})}, **more))

    store("near", [{}, {}, {}])
    store("listed-far-first", [{"job": {"place": 1}}, {"job": {"place": 0}}])
    store("first-hidden", [{"miles": {"miles": 90.0, "sure": True}}, {}])
    store("first-under-way", [{"run": {"status": "running"}}, {}])
    store("sent-today", [{"job": {"sent": 1, "sent_today": True}}, {}])
    store("sent-earlier", [{"status": "applied", "job_id": 20, "job": {"sent": 1}}, {"job": {"sent": 1}}])
    store("skipped-one", [{"status": "skipped", "job_id": 21}, {}])
    store("run-submitted", [{"run": {"status": "submitted"}, "status": "applied", "job_id": 22, "job": {"sent": 1}},
                            {"job": {"sent": 1}}])
    rows.append(_row(len(rows), url=rows[0]["url"], company="Same Address Co"))
    return rows


BASE = {"handled_only": False, "troubleshoot": False, "min_pay": None, "posted_within": None, "within_miles": None,
        "requirements": [], "workplace": [], "job_types": [], "systems": [], "companies": []}
SINGLES = [
    {"handled_only": True}, {"troubleshoot": True}, {"min_pay": 50000}, {"posted_within": 7}, {"posted_within": 30},
    {"within_miles": 25}, {"workplace": ["remote"]}, {"workplace": ["onsite", "hybrid"]}, {"job_types": ["full_time"]},
    {"job_types": ["part_time"]}, {"job_types": ["contract"]}, {"job_types": ["internship", "full_time"]},
    {"systems": ["greenhouse"]}, {"systems": ["workday", "lever"]},
    *[{"requirements": [r]} for r in ("no_clearance", "degree", "day_shift", "travel_25", "entry_level", "not_senior")],
    {"companies": ["acme hardware"]}, {"companies": ["EXAMPLE", "chain near"]}, {"companies": ["nobody"]},
]


def _settings() -> list[dict]:
    """Each filter alone, none, and 40 mixtures of them (the same every run)."""
    dice = random.Random(7)
    mixed = []
    for _ in range(40):
        one = {}
        for part in dice.sample(SINGLES, dice.randint(2, 4)):
            one.update(part)
        if one.get("handled_only"):
            one.pop("troubleshoot", None)  # (the desk never has both)
        mixed.append(one)
    return [{**BASE, **s} for s in [{}, *SINGLES, *mixed]]


def _cases() -> list[dict]:
    saved = [json.loads((DESK_FIXTURES / f"state-{n}.json").read_text(encoding="utf-8")) for n in STATES]
    lists = [s["listings"] for s in saved] + [_made_up()]
    degrees = (None, "high_school", "associate", "bachelor")
    return [{"listings": rows, "settings": settings, "degree": degrees[(i + j) % len(degrees)]}
            for i, rows in enumerate(lists) for j, settings in enumerate(_settings())]


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_recommended_is_what_select_recommended_ticks_on_the_page(srv, monkeypatch):
    """toRecommend() of the desk's page and picks.recommended give the same addresses in the same order, over the
    saved states and made-up rows for every filter, at more than 40 settings."""
    state = json.loads((DESK_FIXTURES / "state-openings.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(Desk, "state", lambda self: copy.deepcopy(state))
    desk = Desk(srv)
    desk.applier.start = lambda: None
    cases = _cases()
    assert len(_settings()) >= 40

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk)
                return await page.evaluate("""(cases) => {
                    const was = state;
                    try {
                      return cases.map(({listings, settings, degree}) => {
                        state = {...was, listings, settings, profile: {...was.profile, degree}};
                        return toRecommend();
                      });
                    } finally { state = was; }
                }""", cases)
        finally:
            await desk.stop()

    on_page = run(go())
    here = [[r["url"] for r in picks.recommended(c["listings"], c["settings"], c["degree"])] for c in cases]
    differ = [(i, c["settings"], c["degree"], a, b) for i, (c, a, b) in enumerate(zip(cases, on_page, here)) if a != b]
    assert not differ, differ[:2]
    assert len({tuple(u) for u in here}) > 20  # (the settings do change what's recommended)


@pytest.mark.parametrize("said,settings,code", [
    ({}, {"handled_only": True}, "not_handled"),
    ({"handled": True}, {"troubleshoot": True}, "handled"),
    ({"pay": {"sure": True, "top": 30000}}, {"min_pay": 50000}, "min_pay"),
    ({"posted_days": 40}, {"posted_within": 7}, "posted_within"),
    ({"miles": {"miles": 80.0, "sure": True}}, {"within_miles": 25}, "within_miles"),
    ({}, {"workplace": ["remote"]}, "workplace"),
    ({}, {"job_types": ["part_time"]}, "job_types"),
    ({}, {"systems": ["lever"]}, "systems"),
    ({"fit": _facts(level="senior")}, {"requirements": ["not_senior"]}, "requirements"),
    ({}, {"companies": ["nobody"]}, "companies"),
])
def test_each_filter_says_which_it_is(said, settings, code):
    assert picks.hides(_row(1, **said), settings, None) == code
    assert picks.hides(_row(1, **said), {}, None) == ""
    if code != "not_handled":  # (what the person has had to do with stays, whatever the filters say)
        assert picks.hides(_row(1, **{**said, "added": True}), settings, None) == ""


def _pick(rows, settings=None, **rules):
    taken, skipped = picks.for_autopilot(rows, {**BASE, **(settings or {})}, None, picks.Rules(**rules))
    return [r["url"] for r in taken], [(s.url, s.code) for s in skipped]


@pytest.mark.parametrize("said,settings,rules,code", [
    ({"added": True}, {}, {}, "theirs_to_send"),
    ({"job_id": 4, "status": "saved"}, {}, {}, "theirs_to_send"),  # (saved for the person another way)
    ({"url": "https://www.linkedin.com/jobs/view/1"}, {}, {}, "theirs_to_send"),
    ({"ats": "linkedin"}, {}, {}, "theirs_to_send"),
    ({}, {}, {"maybe_same": {"https://careers.example.com/job/1"}}, "maybe_same"),
    ({"fit": {"score": 80, "recommended": True, "facts": {"level": ""}}}, {}, {}, "unread"),
    ({"fit": {"score": 80, "recommended": True}}, {}, {}, "unread"),
    ({"miles": None}, {"within_miles": 25}, {}, "far_unknown"),
    ({"miles": {"miles": 5.0, "sure": False}}, {"within_miles": 25}, {}, "far_unknown"),
    ({"pay": {"sure": False, "top": 30000}}, {"min_pay": 50000}, {}, "pay"),
    ({"company": "The Example, Inc."}, {}, {"resting": {"example"}}, "resting"),
    ({"company": "Example, Inc."}, {}, {"week": {"example": 2}}, "employer_week"),
    ({}, {}, {"walled": {"example 1"}, "walled_taken": 3}, "walled"),
])
def test_each_reason_alone_leaves_the_opening_out_with_its_words(said, settings, rules, code):
    row = _row(1, **said)
    assert _pick([row], settings, **rules) == ([], [(row["url"], code)])
    skipped = picks.for_autopilot([row], {**BASE, **settings}, None, picks.Rules(**rules))[1][0]
    assert skipped.words == picks.SKIP_WORDS[code] and skipped.title == row["title"]
    assert _pick([_row(1)]) == ([row["url"] if code != "theirs_to_send" else _row(1)["url"]], [])


def test_a_remote_opening_needs_no_known_distance():
    row = _row(1, miles=None, workplace={"value": "remote", "sure": True})
    assert _pick([row], {"within_miles": 25}) == ([row["url"]], [])


def test_an_employers_week_and_the_days_room_are_counted_as_the_picking_goes():
    rows = [_row(n, company="Acme" if n < 4 else f"Other {n}", fit={"score": 90 - n, "recommended": True,
                                                                     "facts": {"read": True}}) for n in range(8)]
    taken, skipped = _pick(rows, room=3, week={"acme": 0})
    assert taken == [rows[0]["url"], rows[1]["url"], rows[4]["url"]]
    # (Acme's two more are over its week; the openings only the day's room left behind aren't listed)
    assert skipped == [(rows[n]["url"], "employer_week") for n in (2, 3)]
    taken, skipped = _pick(rows, room=5, week={"acme": 1})
    assert taken == [rows[n]["url"] for n in (0, 4, 5, 6, 7)]
    assert skipped == [(rows[n]["url"], "employer_week") for n in (1, 2, 3)]
    assert _pick(rows, room=0)[0] == []


def test_walled_employers_go_last_and_only_three_a_day():
    walled = {f"walled {n}" for n in range(5)}
    rows = [_row(n, company=f"Walled {n}", handled=True) for n in range(5)] + [_row(9, company="Plain")]
    taken, skipped = _pick(rows, walled=walled)
    assert taken == [rows[5]["url"], *[r["url"] for r in rows[:3]]]
    assert skipped == [(r["url"], "walled") for r in rows[3:5]]
    assert len(_pick(rows, walled=walled, walled_taken=2)[0]) == 2


def test_the_order_is_the_likeliest_then_rank_then_nearest_then_newest():
    def one(n, score=80, miles=5.0, days=3, **said):
        return _row(n, fit={"score": score, "recommended": True, "facts": {"read": True}},
                    miles={"miles": miles, "sure": True} if miles is not None else None, posted_days=days, **said)

    want = [one(1, score=61, handled=True),
            one(2, ats="greenhouse", system={"key": "greenhouse"}, score=60),
            one(3, score=95), one(4, miles=1.0), one(5, days=1), one(6, days=9), one(7, days=None),
            one(8, miles=None)]
    rows = list(reversed(want))
    assert _pick(rows, usual={"greenhouse"})[0] == [r["url"] for r in want]


def test_troubleshooting_adds_nothing_to_what_autopilot_takes():
    rows = [_row(1), _row(2, fit={"score": 40, "recommended": False, "blocked": True, "facts": {"read": True}})]
    assert _pick(rows, {"troubleshoot": True}) == ([rows[0]["url"]], [])


KINDS = ["Sales Associate", "Stocker", "Cashier", "Team Member", "Server", "Warehouse Associate"]


@pytest.mark.parametrize("title", [
    "LEAD sales associate", "Overnight Stocking Coach, Management", "Lead Cashier", "Cashier Lead",
    "Sales Associate, Management", "Stocking Coach", "Team Leader Cashier", "Front End Coach - Cashier",
    "Supervisory Cashier", "Cashier/Shift Lead", "Cashier, Assistant Manager", "Stocker Lead (Nights)",
    "Cashier - Store 12, Manager", "Lead - Sales Associate", "Server and Shift Lead", "Warehouse Associate Lead - Dock",
    "Asst Mgr, Cashier",
    "Cashier - Team Lead", "Cashier - Shift Lead", "Stocker (Team Lead)", "Warehouse Associate - Shift Lead",
    "Cashier - Lead", "Sales Associate - Key Holder", "Warehouse Associate Leadperson", "Sales Associate Leadman",
    "Head Cashier", "Server Captain", "Crew Member - Shift Leader", "Cashier - Team Lead - Nights",
    "Team Member Foreman",
    "Warehouse Associate Sergeant", "Sales Associate Keyholder", "Cashier, Team Lead", "Cashier (PT) (Shift Lead 2)",
    "Stocker - Grocery Lead", "Sales Associate - Front End Supervisor", "Cashier (Grocery Lead)",
    "Sales Associate - 3rd Key", "Sales Associate, 2nd Key", "Cashier, Shift Captain",
    "Sales Associate - Coach",  # (a coach's job or the shop: not told apart without a list of shops, so left)
])
def test_a_title_added_for_a_kind_never_counts_for_a_leads_or_a_managers_job(title):
    assert target_hit(title, KINDS, {k.casefold() for k in KINDS}) is None


@pytest.mark.parametrize("title", [
    "Sales Associate", "Part Time Sales Associate", "Cashier (Part Time)", "Cashier, Part Time",
    "Stocker - Overnight", "Overnight Stocking", "Server/Bartender", "Drive-Thru Team Member",
    "Cashier - Lead Hill", "Sales Associate (Lead Ave)", "Cashier - Store Manager Road",
    "Warehouse Associate - Management Drive", "Team Member, Customer Service",
    "Cashier, Risk Management", "Server, Wealth Management", "Stocker, Property Management",
    "Cashier, Facilities Management", "Team Member, Property Management", "Sales Associate, Coach Outlet",
    "Cashier, Lead Hill AR", "Stocker - Head Office", "Cashier, Captain D's", "Cashier - Captain D's",
    "Cashier - 3rd Shift", "Stocker - 2nd Shift",
])
def test_a_title_added_for_a_kind_still_counts_for_the_job_itself(title):
    assert target_hit(title, KINDS, {k.casefold() for k in KINDS}) is not None


def test_a_kinds_title_that_says_lead_itself_still_counts_and_so_does_the_persons_own(monkeypatch):
    monkeypatch.setattr("job_apply.search.hourly_titles", lambda: {**hourly_titles(), "shift lead": ["Shift Lead"]})
    assert target_hit("Shift Lead", ["Shift Lead"], {"shift lead"}) == "Shift Lead"
    assert target_hit("Lead Cashier", ["Cashier"], set()) == "Cashier"  # (in the person's own list: as before)

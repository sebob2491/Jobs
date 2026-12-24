"""How much work the desk does, counted, never timed: its YAML is read with PyYAML's C reader, and each file once until
it changes (the desk parsed question_bank.yaml three times at every poll of its page, and 38 times to plan a form)."""

import asyncio
import contextlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import yaml
from conftest import browser_available, open_desk, person_browser, run
from test_desk import _fit, _stopped_desk

import job_apply.desk as desk_module
from job_apply import autofill, config, search
from job_apply.desk import Desk
from job_apply.pipeline import Run

DATA = sorted([*(config.PLUGIN_ROOT / "data").rglob("*.yaml"), *(config.PLUGIN_ROOT / "templates").glob("*.yaml")])


@pytest.fixture
def parses(real_yaml, monkeypatch) -> list[int]:
    """A count of every YAML text parsed from now on, with the real readers: [n]."""
    count = [0]
    real = yaml.load

    def counted(stream, Loader):
        count[0] += 1
        return real(stream, Loader)
    monkeypatch.setattr(yaml, "load", counted)
    return count


def _as_before(path: Path, text: str) -> None:
    """`text` written over the file, its size and modified time as they were."""
    st = path.stat()
    body = text.replace("\n", os.linesep).encode()  # (as write_text wrote the one before: Windows' own line ends)
    assert len(body) == st.st_size
    path.write_bytes(body)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


# ---------------------------------------------------------------- the reader


@pytest.mark.parametrize("path", DATA, ids=lambda p: p.name)
def test_every_shipped_file_reads_as_the_python_reader_reads_it(path, real_yaml):
    text = path.read_text(encoding="utf-8")
    got, want = config.read_yaml(text), yaml.safe_load(text)
    assert got == want and repr(got) == repr(want)


@pytest.mark.parametrize("text", [
    "a: [1\n", "- a\nb\n", "a: 'x", "a: b: c\n", "a: *x\n", "a: 1\n\tb: 2\n", "a: [1", 'a: "\ud800"', "a: \x07",
    "a: 1\n---\nb: 2\n", "a: !!python/name:os.system x\n",
])
def test_a_typo_is_refused_as_the_python_reader_refuses_it(text, real_yaml):
    def said(read):
        with pytest.raises(yaml.YAMLError) as e:
            read(text)
        mark = getattr(e.value, "problem_mark", None)
        return type(e.value).__name__, mark and mark.line

    assert said(config.read_yaml) == said(yaml.safe_load)


def test_a_typo_in_a_file_read_as_a_stream_names_its_line(job_apply_home, real_yaml):
    config.answers_path().write_text("answers:\n  - match: 'x\n", encoding="utf-8")
    assert "near line 3" in config.answers_problem()


@pytest.mark.parametrize("name", ["profile", "answers", "companies"])
def test_a_tab_after_a_colon_in_the_persons_own_file_is_still_reported(name, job_apply_home, real_yaml):
    """The C reader takes it and the Python one refuses it: read with the C one, the file passed, and saving into it
    later lost the person's comments (the editors refuse the tab)."""
    path = {"profile": config.profile_path(), "answers": config.answers_path(),
            "companies": search.own_companies_path()}[name]
    path.write_text({"profile": "personal:\n  first_name:\tSam\n", "answers": "answers:\t[]\n",
                     "companies": "companies:\n  - name:\tExample Fab\n"}[name], encoding="utf-8")
    if name == "answers":
        assert "near line 1" in config.answers_problem()
        return
    with pytest.raises(ValueError, match="near line 2" if name == "profile" else "companies.yaml"):
        config.Profile.load() if name == "profile" else search.load_companies()


@pytest.mark.parametrize("entry", [
    '- {match: Do you have a car?, answer: "Yes"}',  # (a "?" in a flow mapping)
    '- {match: night, answer: "Yes", options: [Barista?, Cashier]}',
    '- match: night\n    note: |#x\n    answer: "Yes"',
])
def test_the_persons_own_file_the_editors_cannot_edit_is_not_rewritten(entry, job_apply_home, real_yaml):
    """The C reader takes more than the Python one, which the desk's editors use: read with it, such a file passed, and
    the next answer saved rewrote it without the person's comments."""
    text = f"# my own notes: keep these\nanswers:\n  {entry}  # asked by the bakery\n"
    config.answers_path().write_text(text, encoding="utf-8")
    assert "typo" in config.answers_problem()
    with pytest.raises(ValueError):
        config.save_answer("Can you lift 50 pounds?", "Yes")
    assert config.answers_path().read_text(encoding="utf-8") == text


def test_the_c_reader_is_used_where_pyyaml_has_it(real_yaml, monkeypatch):
    used = []
    real = yaml.load
    monkeypatch.setattr(yaml, "load", lambda stream, Loader: used.append(Loader) or real(stream, Loader))
    assert config.read_yaml("a: 1") == {"a": 1}
    assert used == [getattr(yaml, "CSafeLoader", yaml.SafeLoader)]


# ---------------------------------------------------------------- once until it changes


def _shipped_reads():
    return (config.question_bank(), config.handled_employers(), config.job_kinds(), config.starter_titles(),
            search.load_companies(shipped=True))


def test_the_shipped_files_are_read_once(job_apply_home, parses):
    first = _shipped_reads()
    after_first = parses[0]
    assert _shipped_reads() == first
    assert parses[0] == after_first


def test_what_is_handed_out_is_the_callers_own(job_apply_home):
    config.save_answer("Do you like forklifts?", "Yes")
    search.own_companies_path().write_text("companies:\n  - name: Example Fab\n    search: {greenhouse: example}\n",
                                           encoding="utf-8")
    first = (*_shipped_reads(), config.saved_answers(), search.load_companies())
    bank, handled, kinds, titles, companies, answers, own = (*_shipped_reads(), config.saved_answers(),
                                                             search.load_companies())
    choices = next(q for q in bank if q.get("choices"))["choices"]
    choices.append("changed")
    bank[0]["ask"] = "changed"
    handled.clear()
    kinds[0]["titles"].append("changed")
    titles.clear()
    companies[0]["search"].clear()
    answers[0]["answer"] = "changed"
    own[0]["search"]["greenhouse"] = "changed"
    assert (*_shipped_reads(), config.saved_answers(), search.load_companies()) == first


def test_an_answer_changed_by_hand_is_read_though_size_and_time_are_as_before(job_apply_home):
    path = config.answers_path()
    path.write_text("answers:\n  - match: forklift\n    answer: 'Yes'\n", encoding="utf-8")
    assert config.saved_answers()[0]["answer"] == "Yes"
    _as_before(path, "answers:\n  - match: forklift\n    answer: 'No!'\n")
    assert config.saved_answers()[0]["answer"] == "No!"


def test_an_own_employer_list_changed_by_hand_is_read_though_size_and_time_are_as_before(job_apply_home):
    path = search.own_companies_path()
    path.write_text("companies:\n  - name: Example Fab\n", encoding="utf-8")
    assert [c["name"] for c in search.load_companies()] == ["Example Fab"]
    _as_before(path, "companies:\n  - name: Example Lab\n")
    assert [c["name"] for c in search.load_companies()] == ["Example Lab"]


def test_a_shipped_file_that_changes_or_moves_is_read_again(job_apply_home, tmp_path, monkeypatch):
    one, two = tmp_path / "one.yaml", tmp_path / "two.yaml"
    one.write_text("employers: [First]\n", encoding="utf-8")
    two.write_text("employers: [Other]\n", encoding="utf-8")
    path = [one]
    monkeypatch.setattr(config, "data_file", lambda name: path[0])
    assert config.handled_employers() == {"first"}
    one.write_text("employers: [Second]\n", encoding="utf-8")
    assert config.handled_employers() == {"second"}
    path[0] = two  # (a list update: the pack's file in the shipped one's place)
    assert config.handled_employers() == {"other"}


def test_a_file_that_does_not_parse_is_not_kept(job_apply_home, parses):
    path = config.answers_path()
    path.write_text("answers: [\n", encoding="utf-8")
    assert config.answers_problem()
    tried = parses[0]
    assert config.answers_problem()
    assert parses[0] > tried
    path.write_text("answers: []\n", encoding="utf-8")
    assert config.answers_problem() is None


# ---------------------------------------------------------------- the budget


def _home(srv) -> Desk:
    """200 openings listed, 40 jobs tracked and 60 remembered answers, 20 of them common questions'."""
    desk = Desk(srv)
    desk.listings = [{"company": f"Example Fab {i % 30}", "title": f"Field Service Engineer {i}",
                      "url": f"https://careers.example.com/{i}", "location": "Phoenix, AZ",
                      "fit": {"score": 80, "reasons": [], "concerns": [], "recommended": True}} for i in range(200)]
    for i in range(40):
        srv.add_job(url=f"https://jobs.example.com/{i}", title=f"Equipment Technician {i}", company="Example Litho")
    for q in config.question_bank()[:20]:
        config.save_bank_answer(q["id"], (q.get("choices") or ["2"])[0])
    for i in range(40):
        config.save_answer(f"Have you used tool number {i}?", "Yes")
    return desk


def test_a_second_look_at_the_desk_parses_no_yaml(srv, job_apply_home, parses):
    desk = _home(srv)
    first = desk.state()
    assert len(first["listings"]) >= 200
    parses[0] = 0
    desk.state()
    assert parses[0] == 0


def test_planning_a_form_of_common_questions_parses_no_yaml(job_apply_home, parses):
    bank = config.question_bank()[:20]
    for q in bank:
        config.save_bank_answer(q["id"], (q.get("choices") or ["2"])[0])
    prof = config.Profile.load()
    fields = [{"id": f"f{i}", "kind": "radio_group" if q.get("choices") else "text",
               "label": q.get("example") or q["ask"], "options": [str(c) for c in q.get("choices") or []]}
              for i, q in enumerate(bank)]
    planned = autofill.plan_autofill(fields, prof)  # (the first reading of each file)
    parses[0] = 0
    assert autofill.plan_autofill(fields, prof) == planned
    assert parses[0] == 0
    said = [p for p in planned["to_fill"] if p["id"] in {f["id"] for f in fields}]
    assert len(said) >= 15, "the form's common questions are answered, so their rules were looked at"


# ---------------------------------------------------------------- the rows kept, and nothing changed in a few bytes


class _Page:
    """The desk's answers as the page asks for them: what it has of the last one said in the next ask."""

    def __init__(self, desk: Desk):
        self.desk, self.have, self.rev, self.rows, self.state = desk, "", "", [], {}

    def look(self) -> dict:
        """The state the page holds after one refresh, joined as desk.html's load() joins it."""
        said = json.loads(self.desk.wire(self.have, self.rev))
        if "same" in said:
            return said
        self.have, self.rev = said["listings_rev"], said["rev"]
        self.rows = said.get("listings", self.rows)
        for r in self.rows:
            run = said["runs"].get(str(r["job_id"])) if r["job_id"] is not None else None
            r.setdefault("unrun", r["new"])
            r["run"], r["new"] = run, r["unrun"] and run is None
        self.state = {**said, "listings": self.rows}
        return said

    def row(self, url: str) -> dict:
        return next(r for r in self.state["listings"] if r["url"] == url)


@pytest.fixture
def made(monkeypatch) -> list[int]:
    """A count of the times the rows are made: [n]. The clock's part of their key is held still."""
    monkeypatch.setattr(desk_module, "ROWS_FOR", 10 ** 12)
    count = [0]
    real = Desk._make_rows

    def counted(self, *args):
        count[0] += 1
        return real(self, *args)
    monkeypatch.setattr(Desk, "_make_rows", counted)
    return count


def test_a_second_poll_with_nothing_changed_costs_next_to_nothing(srv, job_apply_home, parses, made):
    desk = _home(srv)
    page = _Page(desk)
    first = page.look()
    assert len(first["listings"]) >= 240 and made[0] == 1
    statements: list[str] = []
    srv.tracker().conn.set_trace_callback(statements.append)
    parses[0] = made[0] = 0
    body = desk.wire(page.have, page.rev)
    srv.tracker().conn.set_trace_callback(None)
    assert json.loads(body) == {"same": page.rev} and len(body) < 200
    assert (parses[0], made[0]) == (0, 0)
    assert len(statements) <= 12, statements


def test_the_rows_are_not_sent_again_to_a_page_that_has_them(srv, job_apply_home, made):
    desk = _home(srv)
    page = _Page(desk)
    page.look()
    desk.applier.paused = True
    said = page.look()
    assert said["paused"] is True and "listings" not in said and made[0] == 1
    fresh = json.loads(desk.wire("", ""))
    assert len(fresh["listings"]) >= 240, "a page with nothing is sent all of it"


def _changes():
    """Each thing that changes what the page shows: what is done, and what the next look must hold."""
    url = "https://careers.example.com/3"

    def edit_profile(desk, srv):
        path = config.profile_path()
        said = path.read_text(encoding="utf-8").replace("first_name: Sam", "first_name: Pam")
        path.write_text(said, encoding="utf-8")

    def edit_profile_unseen_by_stat(desk, srv):
        path = config.profile_path()
        _as_before(path, path.read_text(encoding="utf-8").replace("first_name: Sam", "first_name: Pam"))

    def edit_answers(desk, srv):  # (a common question not answered before: its card shows it)
        config.save_bank_answer(config.question_bank()[25]["id"], "Yes")

    def add_job(desk, srv):
        srv.add_job(url="https://jobs.example.com/new", title="Pasted Technician", company="Example Etch")

    def another_commits(desk, srv):  # (another program's write: Claude's plugin beside the desk)
        with contextlib.closing(sqlite3.connect(config.db_path())) as other, other:
            other.execute("UPDATE jobs SET title = 'Renamed' WHERE url = 'https://jobs.example.com/1'")

    def queue(desk, srv):
        desk.apply([url], [], submit=False)

    def search_ends(desk, srv):
        desk.listings = desk.listings[:5]
        desk.search.update(status="done", at=1.0)

    def setting(desk, srv):
        desk.min_pay = 50000

    def new_visit(desk, srv):
        desk.saw(now=desk.last_seen + desk_module.VISIT_GAP + 1)

    def named(said, page):
        return page.state["profile"]["name"].startswith("Pam")
    return {
        "profile edited": (edit_profile, named),
        "profile edited, same size and time": (edit_profile_unseen_by_stat, named),
        "answers edited": (edit_answers, lambda said, page: any(
            q["id"] == config.question_bank()[25]["id"] and q["answer"] == "Yes" for q in page.state["bank"])),
        "a job added": (add_job, lambda said, page: page.row("https://jobs.example.com/new")["added"]),
        "another connection's commit": (another_commits, lambda said, page: any(
            r["title"] == "Renamed" for r in page.state["listings"])),
        "not interested": (lambda desk, srv: desk.not_interested(url),
                           lambda said, page: page.row(url)["not_interested"]),
        "a pause": (lambda desk, srv: desk.applier.pause_queue(), lambda said, page: page.state["paused"]),
        "a job queued": (queue, lambda said, page: page.row(url)["job_id"] and page.state["queued"]),
        "a search ends": (search_ends, lambda said, page: page.row("https://careers.example.com/4")
                          and not any(r["url"] == "https://careers.example.com/5" for r in page.state["listings"])),
        "a setting pressed": (setting, lambda said, page: page.state["settings"]["min_pay"] == 50000),
        "a new visit": (new_visit, lambda said, page: page.state["seen"]["since"] and "listings" in said),
    }


@pytest.mark.parametrize("name", _changes())
def test_each_change_is_seen_at_the_next_poll(name, srv, job_apply_home, made):
    change, shows = _changes()[name]
    desk = _home(srv)
    desk.applier.start = lambda: None
    desk.saw(now=1000.0)
    for item in desk.listings:
        desk.found[item["url"]] = 1500.0
    page = _Page(desk)
    page.look()
    assert "same" in page.look()
    made[0] = 0
    change(desk, srv)
    said = page.look()
    assert made[0] == (0 if name in ("a pause", "a setting pressed") else 1)
    assert "same" not in said and shows(said, page), said.keys()
    assert "same" in page.look(), "and then nothing is new again"


def test_a_list_update_is_seen_at_the_next_poll(srv, job_apply_home, tmp_path, monkeypatch, made):
    desk = _home(srv)
    page = _Page(desk)
    page.look()
    assert page.row("https://careers.example.com/0")["handled"] is False
    newer = tmp_path / "desk_handled.yaml"
    newer.write_text("employers: [Example Fab 0]\n", encoding="utf-8")
    monkeypatch.setattr(config, "data_file", lambda name: newer if name == "desk_handled.yaml"
                        else config.PLUGIN_ROOT / "data" / name)
    page.look()
    assert page.row("https://careers.example.com/0")["handled"] is True


def test_one_tracker_write_makes_the_rows_once(srv, job_apply_home, made):
    desk = _home(srv)
    page = _Page(desk)
    page.look()
    made[0] = 0
    srv.tracker().update(1, status="applied")
    page.look()
    page.look()
    assert made[0] == 1


def test_a_profile_saved_while_a_state_is_made_is_seen_at_the_next_one(srv, job_apply_home, made, monkeypatch):
    """What is kept goes by the profile it was made from: kept under the file as it had become, the old profile's
    common questions and home town stayed until something else changed."""
    desk = _home(srv)
    path = config.profile_path()
    old = path.read_text(encoding="utf-8")
    data = yaml.safe_load(old)
    data["history"]["us_military"] = False
    data["personal"]["address"].update(city="Tucson", postal_code="85701")
    new = yaml.safe_dump(data)
    config.save_bank_answer("military_service", "")
    real = config.Profile.load
    due = [True]

    def saved_meanwhile(path_=None):
        out = real(path_)
        if due:
            due.clear()
            path.write_text(new, encoding="utf-8")  # (another program's save, just after the state's own reading)
        return out
    monkeypatch.setattr(config.Profile, "load", saved_meanwhile)
    before = desk.state()
    assert "military_service" in {q["id"] for q in before["bank"]} and not due
    after = desk.state()
    assert "military_service" not in {q["id"] for q in after["bank"]}
    assert "Tucson" in after["profile"]["home"]
    assert made[0] == 2


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("ago", [60, 8 * 3600])
def test_the_rows_made_ready_are_the_ones_the_pages_first_state_uses(ago, srv, job_apply_home, made):
    """The page tells the desk of its look before it first asks for the state: after half an hour away that begins a
    new visit, which what is New goes by, and the rows made ready must be that visit's."""
    desk = _home(srv)
    desk.applier.start = lambda: None  # (the queue isn't worked here)
    desk.last_seen = time.time() - ago
    desk.seen_since = desk.last_seen - 9000

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            await asyncio.wait({desk._ready_task})
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", trust_env=False, timeout=30,
                                         headers={"x-desk-token": desk.token}) as c:
                (await c.post("/api/seen", json={})).raise_for_status()  # (as the page's load() does)
                (await c.get("/api/state?have=&rev=")).raise_for_status()
        finally:
            await desk.stop()

    run(go())
    assert made[0] == 1


def test_indeed_off_does_not_make_the_rows_at_every_poll(srv, job_apply_home, made):
    path = config.profile_path()
    path.write_text(path.read_text(encoding="utf-8") + "settings: {indeed_search: false}\n", encoding="utf-8")
    desk = _home(srv)
    page = _Page(desk)
    page.look()
    page.look()
    assert made[0] == 1


def test_the_kept_rows_give_the_state_a_fresh_look_gives(srv, job_apply_home, made):
    """state() keeps its shape: with the rows kept, key for key what it is with them made afresh, runs and New and all;
    and what the page joins from the wire is the same again."""
    desk, jobs = _stopped_desk(srv, {"Example Stuck": dict(status="needs_you", need="questions"),
                                     "Example Done": dict(status="done")})
    desk.saw(now=1000.0)
    desk.saw(now=1000.0 + desk_module.VISIT_GAP + 1)
    desk.found = {item["url"]: 2000.0 for item in desk.listings}
    desk.listings = [*desk.listings, {"company": "Example Fab", "title": "Etch Technician",
                                      "url": "https://example.com/new", "location": "Tempe, AZ"}]
    desk.found["https://example.com/new"] = 2000.0
    desk.state()
    kept = desk.state()
    assert made[0] == 1
    desk._rows_kept = None
    fresh = desk.state()
    assert made[0] == 2 and kept == fresh and list(kept) == list(fresh)
    assert [r["new"] for r in kept["listings"]] == [False, False, True]
    assert kept["listings"][0]["run"]["job_id"] == jobs["Example Stuck"]
    page = _Page(desk)
    page.look()
    joined = [{k: v for k, v in r.items() if k != "unrun"} for r in page.rows]
    assert joined == json.loads(json.dumps(fresh["listings"]))


def test_a_state_made_elsewhere_is_sent_whole(srv, job_apply_home, monkeypatch):
    desk = Desk(srv)
    monkeypatch.setattr(Desk, "state", lambda self: {"listings": [], "version": "x"})
    assert json.loads(desk.wire("abc", "def")) == {"listings": [], "version": "x"}


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_refused_switch_shows_off_again_and_a_run_shows_when_only_the_runs_were_sent(srv, job_apply_home):
    desk, _ = _stopped_desk(srv, {})
    desk.listings = [{"company": "Example Fab", "title": "Technician", "url": "https://example.com/1",
                      "location": "Phoenix, AZ", "fit": _fit(80)}]
    job = srv.add_job(url="https://example.com/1", title="Technician", company="Example Fab")["job"]
    polls: list[dict] = []

    async def refuse(route):
        await route.fulfill(status=400, content_type="application/json", body='{"error": "refused"}')

    async def heard(response):
        if "/api/state" in response.url:
            polls.append(await response.json())

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
                page.on("response", heard)
                await open_desk(page, desk, "openings")
                await page.route("**/api/settings", refuse)
                for switch in ("handled-only", "auto"):
                    await page.evaluate("(id) => document.getElementById(id).click()", switch)
                    await page.wait_for_function("(id) => !document.getElementById(id).checked", arg=switch,
                                                 timeout=8000)
                await page.wait_for_timeout(2000)
                assert "same" in polls[-1], polls[-1].keys()
                run_ = Run(job["id"], "Technician", "Example Fab", reason="Waiting.", status="needs_you",
                           need="questions")
                run_.paused_at = 1000.0
                before = len(polls)
                desk.applier.runs[job["id"]] = run_
                await page.wait_for_function("(id) => state.listings.some((r) => r.run && r.job_id === id)",
                                             arg=job["id"], timeout=8000)
                assert all("listings" not in said for said in polls[before:]), "the rows weren't sent again"
                await browser.close()
        finally:
            await desk.stop()

    run(go())


# ---------------------------------------------------------------- a quicker start for a desk run on its own


def _fresh(code: str, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """`code` run in a Python of its own, with this test's home and environment."""
    env = {**os.environ, "JOB_APPLY_NEVER_SUBMIT": "1"}  # (and no list updates looked for)
    return subprocess.run([sys.executable, "-c", code, *args], env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)


def test_the_desk_and_the_tools_are_imported_without_the_mcp_package():
    said = _fresh("import sys, job_apply.desk, job_apply.server; print('mcp' in sys.modules)")
    assert said.stdout.strip() == "False", said.stderr[-2000:]


_ON_ITS_OWN = """
import json, logging, sys, threading, time, urllib.request
from job_apply import desk_open

def page():
    for _ in range(600):
        time.sleep(0.1)
        desk = getattr(sys.modules.get("job_apply.desk"), "_desk", None)
        if desk is not None and desk.port and desk_open.watch_path(desk.port).exists():
            break
    base = f"http://127.0.0.1:{desk.port}"
    head = {"x-desk-token": desk.token, "content-type": "application/json"}
    ask = lambda path, data=None: urllib.request.urlopen(
        urllib.request.Request(base + path, data=data, headers=head), timeout=60).read()
    print("standalone", json.loads(ask("/api/state"))["standalone"], flush=True)
    logging.getLogger("job_apply.tracker").info("a line for the terminal")
    ask("/api/quit", b"{}")

threading.Thread(target=page, daemon=True).start()
ended = desk_open.main(["--no-browser", "--port", "0"])
print("ended", ended, "mcp", "mcp" in sys.modules, flush=True)
"""


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_desk_run_on_its_own_serves_and_quits_without_the_mcp_package():
    said = _fresh(_ON_ITS_OWN)
    assert "standalone True" in said.stdout and "ended 0 mcp False" in said.stdout, said.stdout + said.stderr[-3000:]
    assert "a line for the terminal" in said.stderr  # (what was logged to the terminal before still is)


def test_a_second_start_loads_none_of_what_a_desk_is_made_of(srv, job_apply_home):
    desk = Desk(srv)
    desk.applier.start = lambda: None  # (the queue isn't worked here)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            return await asyncio.to_thread(_fresh, "import sys\n"
                                           "from job_apply import desk_open\n"
                                           "ended = desk_open.main(['--no-browser', '--port', sys.argv[1]])\n"
                                           "print(ended, sorted(m for m in ('job_apply.desk', 'job_apply.server', "
                                           "'playwright', 'uvicorn', 'httpx', 'mcp') if m in sys.modules))",
                                           str(desk.port))
        finally:
            await desk.stop()

    said = run(go())
    assert "already running" in said.stdout and said.stdout.strip().endswith("0 []"), said.stdout + said.stderr[-2000:]


def test_the_tools_claude_is_offered_are_the_ones_listed_before(job_apply_home, tmp_path):
    """The server started and asked over stdio lists the tools the skills evals' mocks have, by name."""
    spec = importlib.util.spec_from_file_location("mcp_handshake",
                                                  config.PLUGIN_ROOT / "server" / "scripts" / "mcp_handshake.py")
    handshake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handshake)
    command = tmp_path / "mcp.json"
    command.write_text(json.dumps({"mcpServers": {"job-apply": {"command": sys.executable,
                                                                "args": ["-m", "job_apply.server"]}}}),
                       encoding="utf-8")
    names = handshake.handshake(config.PLUGIN_ROOT, dict(os.environ), 120, mcp_json=command)
    mocks = config.PLUGIN_ROOT / "evals" / "mocks" / "job-apply" / "_tools.json"
    assert sorted(names) == sorted(t["name"] for t in json.loads(mocks.read_text(encoding="utf-8"))["tools"])


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_first_state_waits_for_the_one_being_made_ready(srv, job_apply_home, made, monkeypatch):
    """The rows are made once the desk serves, before the page asks; a state asked for meanwhile waits for them."""
    desk = _home(srv)
    desk.applier.start = lambda: None  # (the queue isn't worked here)
    going, release = threading.Event(), threading.Event()
    counted = Desk._make_rows

    def held(self, *args):
        going.set()
        assert release.wait(30)
        return counted(self, *args)
    monkeypatch.setattr(Desk, "_make_rows", held)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            assert await asyncio.to_thread(going.wait, 30), "the rows weren't made ready"
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", trust_env=False,
                                         timeout=30) as c:
                asked = asyncio.create_task(c.get("/api/state?have=&rev=", headers={"x-desk-token": desk.token}))
                await asyncio.sleep(0.5)
                waited = not asked.done()
                release.set()
                said = (await asked).json()
            return waited, len(said["listings"])
        finally:
            release.set()
            await desk.stop()

    waited, rows = run(go())
    assert waited and rows >= 240 and made[0] == 1

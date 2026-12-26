"""Find jobs shows each employer's openings as it answers, reads their postings meanwhile, and ends with what a search
that reports nothing until its end would give."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time

import httpx
import pytest
import yaml
from conftest import browser_available, open_desk, person_browser
from test_desk import _fit
from test_desk_buttons import _idle_desk

import job_apply.config as config
import job_apply.desk as desk_module
import job_apply.pipeline as pipeline
import job_apply.postings as postings
import job_apply.recommend as recommend_module
import job_apply.search as search_module
from job_apply.config import Profile
from job_apply.desk import Desk
from job_apply.postings import FetchError, Posting
from job_apply.recommend import recommend

TEXT = "Maintain and repair semiconductor equipment at customer sites. " * 8


def employers(home, *boards: str) -> None:
    (home / "companies.yaml").write_text(yaml.safe_dump(
        {"companies": [{"name": b.title(), "search": {"greenhouse": b}} for b in boards]}), encoding="utf-8")


def job(board: str, i: int, title: str = "Field Service Engineer", where: str = "Phoenix, AZ") -> dict:
    return {"id": i, "title": title, "absolute_url": "", "location": {"name": where}}


def serve(monkeypatch, boards: dict[str, list[dict]], wait) -> list[str]:
    """Greenhouse boards answered from `boards`, each after `wait(board)`. The boards asked, in order."""
    asked: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        board = request.url.path.split("/")[3]
        asked.append(board)
        await wait(board)
        return httpx.Response(200, json={"jobs": boards[board]})

    monkeypatch.setattr(search_module, "_plain_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return asked


def reader(read: list[str], refused: tuple[str, ...] = ()):
    async def fetch(url: str) -> Posting:
        read.append(url)
        if any(x in url for x in refused):
            raise RuntimeError("HTTP 500")
        return Posting(url=url, location="Phoenix, AZ", description=TEXT)
    return fetch


async def until(check, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "waited too long"
        await asyncio.sleep(0.01)


def test_an_employers_openings_show_while_others_are_still_searched_and_stop_keeps_them(srv, job_apply_home,
                                                                                        monkeypatch):
    employers(job_apply_home, "fast", "slow")
    gate: dict = {}

    async def wait(board):
        if board == "slow":
            await gate.setdefault("slow", asyncio.Event()).wait()

    serve(monkeypatch, {"fast": [job("fast", 1)], "slow": [job("slow", 2)]}, wait)
    desk = Desk(srv)
    desk.fetch = reader([])
    # an earlier search's openings: an employer's stay until its new answer is in
    desk.listings = [{"url": f"https://example.com/{n}", "title": "Field Service Engineer", "company": n,
                      "fit": {"score": 10, "concerns": [], "recommended": False}} for n in ("Fast", "Slow")]

    async def go():
        task = asyncio.create_task(desk.find_jobs())
        desk._search_task = task
        await until(lambda: any("posting" in r for r in desk.listings))
        assert desk.search["status"] == "running" and (desk.search["looked"], desk.search["of"]) == (1, 2)
        assert sorted(r["company"] for r in desk.listings) == ["Fast", "Slow"]
        assert [r["url"] for r in desk.listings if r["company"] == "Slow"] == ["https://example.com/Slow"]
        fast = next(r for r in desk.listings if r["company"] == "Fast")
        assert fast["fit"]["recommended"] and fast["url"].endswith("/jobs/1")
        assert await desk.stop_search()
        assert desk.search["status"] == "done" and len(desk.listings) == 2

    asyncio.run(go())
    saved = json.loads((job_apply_home / "recommendations.json").read_text(encoding="utf-8"))
    assert {r["company"] for r in saved["results"]} == {"Fast", "Slow"}


def test_openings_cleared_while_a_search_runs_are_never_merged_back(srv, job_apply_home, monkeypatch):
    employers(job_apply_home, "fast", "slow")
    gate: dict = {}

    async def wait(board):
        if board == "slow":
            await gate.setdefault("slow", asyncio.Event()).wait()

    serve(monkeypatch, {"fast": [job("fast", 1)], "slow": [job("slow", 2)]}, wait)
    desk = Desk(srv)
    desk.fetch = reader([])

    async def go():
        task = asyncio.create_task(desk.find_jobs())
        desk._search_task = task
        await until(lambda: desk.listings)
        desk._forget_openings()
        gate["slow"].set()
        await task
        assert desk.listings == []

    asyncio.run(go())


BOARDS = {
    "alpha": [job("alpha", 1), job("alpha", 2, where="Tucson, AZ"), job("alpha", 3, "Accountant")],
    "bravo": [job("bravo", 4, "Equipment Technician"), job("bravo", 5, "Equipment Technician", "Mesa, AZ"),
              job("bravo", 6, "Customer Engineer", "3 Locations")],
    "charlie": [job("charlie", 7), job("charlie", 8, "Senior Field Service Engineer")],
    "delta": [],
}


def run(monkeypatch, delays: dict[str, float], *, watched: bool = True, read: list[str] | None = None,
        refused: tuple[str, ...] = ()) -> list[tuple]:
    from job_apply import server

    async def wait(board):
        await asyncio.sleep(delays.get(board, 0))

    serve(monkeypatch, BOARDS, wait)

    async def search(query, location, limit):
        token = None if watched else search_module.WATCH.set(None)
        try:
            return await server.search_company_jobs(query, location=location, limit_per_company=limit)
        finally:
            if token is not None:
                search_module.WATCH.reset(token)

    out = asyncio.run(recommend(Profile.load(), search, read_postings=3,
                                fetch=reader([] if read is None else read, refused)))
    return [(r["url"], r["fit"]["score"], r["fit"]["recommended"], tuple(r["fit"]["concerns"]), "posting" in r)
            for r in out["results"]]


ORDERS = [{"alpha": 0, "bravo": 0.02, "charlie": 0.04, "delta": 0.06},
          {"alpha": 0.06, "bravo": 0.04, "charlie": 0.02, "delta": 0},
          {"alpha": 0.02, "bravo": 0.06, "charlie": 0, "delta": 0.04}]


@pytest.mark.parametrize("most", [150, 3])
def test_the_search_ends_with_the_same_openings_whatever_order_the_employers_answer_in(job_apply_home, monkeypatch,
                                                                                       most):
    employers(job_apply_home, *BOARDS)
    monkeypatch.setattr(recommend_module, "READ_AT_MOST", most)
    plain: list[str] = []
    expected = run(monkeypatch, ORDERS[0], watched=False, read=plain, refused=("/jobs/7",))
    assert len(plain) == min(most, len(plain)) and any(r[4] for r in expected)
    for delays in ORDERS:
        read: list[str] = []
        assert run(monkeypatch, delays, read=read, refused=("/jobs/7",)) == expected
        assert sorted(read) == sorted(plain)  # no posting read more than a search that waits would read it


def test_postings_are_read_while_the_employers_are_still_searched(job_apply_home, monkeypatch):
    employers(job_apply_home, "alpha", "charlie")
    read: list[str] = []
    seen: list[int] = []

    async def wait(board):
        if board == "charlie":
            for _ in range(500):
                if read:
                    break
                await asyncio.sleep(0.01)
            seen.append(len(read))

    serve(monkeypatch, BOARDS, wait)
    from job_apply import server

    async def search(query, location, limit):
        return await server.search_company_jobs(query, location=location, limit_per_company=limit)

    asyncio.run(recommend(Profile.load(), search, fetch=reader(read)))
    assert seen and seen[0] > 0


def test_of_the_same_job_the_nearest_is_read_and_the_others_last(job_apply_home, monkeypatch):
    """Home is Chandler: of an employer's two openings for one job, Mesa's is nearer than Tucson's."""
    employers(job_apply_home, "alpha", "charlie")
    monkeypatch.setattr(recommend_module, "READ_AT_MOST", 2)
    boards = {"alpha": [job("alpha", 1, where="Tucson, AZ"), job("alpha", 2, where="Mesa, AZ")],
              "charlie": [job("charlie", 7, "Equipment Technician", "Tempe, AZ")]}

    async def wait(board):
        return None

    serve(monkeypatch, boards, wait)
    read: list[str] = []
    from job_apply import server

    async def search(query, location, limit):
        return await server.search_company_jobs(query, location=location, limit_per_company=limit)

    asyncio.run(recommend(Profile.load(), search, fetch=reader(read)))
    assert sorted(u.rsplit("/", 1)[-1] for u in read) == ["2", "7"]


def test_a_posting_on_a_workday_data_centre_waits_for_that_centres_searches(job_apply_home):
    """A read refused there would rest the data centre, and the searches still to be sent there would be dropped."""
    read: list[str] = []
    one = "https://one.wd1.myworkdayjobs.com/External/job/Phoenix-AZ/T_1"
    two = "https://two.wd5.myworkdayjobs.com/External/job/Phoenix-AZ/T_2"

    async def go():
        reading = recommend_module._Reading(Profile.load(), None, "field service", "AZ", reader(read), None)
        reading.expect({"One": {"wd1.myworkdayjobs.com"}, "Two": {"wd5.myworkdayjobs.com"},
                        "Other": {"wd1.myworkdayjobs.com"}})
        reading.found("One", [{"company": "One", "title": "Field Service Engineer", "url": one,
                               "location": "Phoenix, AZ"}], "")
        reading.found("Two", [{"company": "Two", "title": "Field Service Engineer", "url": two,
                               "location": "Phoenix, AZ"}], "")
        await asyncio.sleep(0.05)
        assert read == [two]  # (Other is still to be searched on wd1)
        reading.found("Other", [], "")
        await asyncio.sleep(0.05)
        assert sorted(read) == sorted([one, two])
        await reading.stop()

    asyncio.run(go())


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_ticked_row_stays_where_it_is_while_openings_come_in_and_the_order_returns_at_the_end(srv, job_apply_home):
    desk = _idle_desk(srv)

    def opening(i, score):
        return {"company": "Example Fab", "title": f"Job {i}", "url": f"https://careers.example.com/{i}",
                "location": "Phoenix, AZ", "fit": _fit(score), "posted": f"{20 - i} days ago"}

    desk.listings = [opening(1, 90), opening(2, 80), {**opening(3, 70), "as_of": time.time()}]
    desk.search.update(status="running", started=time.time(), looked=38, of=107)
    titles = "() => [...document.querySelectorAll('#rows li.row a.title')].map((a) => a.innerText)"

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await page.wait_for_selector("#rows li.row")
                assert "38 of 107 employers looked at" in await page.inner_text("#searched")
                assert "as of " in await page.inner_text("#rows li.row:has([data-pick$='/3'])")
                assert "as of " not in await page.inner_text("#rows li.row:has([data-pick$='/1'])")
                await page.check("[data-pick='https://careers.example.com/2']")
                desk.listings = [opening(4, 99), opening(1, 90), opening(2, 80), opening(5, 75), opening(3, 70)]
                await page.wait_for_function("() => document.querySelectorAll('#rows li.row').length === 5")
                assert await page.evaluate(titles) == ["Job 1", "Job 2", "Job 4", "Job 5", "Job 3"]
                # a sort the person picks meanwhile is the order shown, a ticked row or not
                await page.click("[data-f=sort] summary")
                await page.click("[data-sort=newest]")
                assert await page.evaluate(titles) == ["Job 5", "Job 4", "Job 3", "Job 2", "Job 1"]
                await page.click("[data-f=sort] summary")
                await page.click("[data-sort=fit]")
                assert await page.evaluate(titles) == ["Job 4", "Job 1", "Job 2", "Job 5", "Job 3"]
                desk.search.update(status="done", at=time.time())
                await page.wait_for_function(
                    "() => document.querySelector('#rows li.row a.title').innerText === 'Job 4'")
                assert await page.evaluate(titles) == ["Job 4", "Job 1", "Job 2", "Job 5", "Job 3"]
                await browser.close()
        finally:
            await desk.stop()

    asyncio.run(go())


def test_employers_with_a_match_last_time_are_asked_first_then_those_the_desk_handles(srv, job_apply_home,
                                                                                       monkeypatch):
    employers(job_apply_home, "plain", "handled", "matched")
    monkeypatch.setattr(search_module, "EMPLOYERS_AT_ONCE", 1)
    monkeypatch.setattr(config, "handled_employers", lambda: {"handled"})

    async def wait(board):
        return None

    asked = serve(monkeypatch, {b: [job(b, 1)] for b in ("plain", "handled", "matched")}, wait)
    desk = Desk(srv)
    desk.fetch = reader([])
    desk.listings = [{"url": "https://example.com/m", "title": "Field Service Engineer", "company": "Matched",
                      "title_match": True, "fit": {"score": 80, "concerns": [], "recommended": True}}]
    asyncio.run(desk.find_jobs())
    assert asked == ["matched", "handled", "plain"]


def browser_boards(home, monkeypatch, srv, *names: str) -> dict:
    """`names` as iCIMS employers (the browser's) beside one Greenhouse board, and a browser that takes a moment for
    each page; what happened, in order, and how many pages were open at once at most."""
    (home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": "Plain", "search": {"greenhouse": "plain"}},
        *({"name": n, "search": {"icims": n.lower()}} for n in names)]}), encoding="utf-8")
    seen: dict = {"events": [], "open": 0, "most": 0, "portal": {}, "views": []}

    async def frames(url, inner=None):
        portal = url.split("//")[1].split(".")[0]
        seen["events"].append(f"page {portal}")
        seen["open"] += 1
        seen["most"] = max(seen["most"], seen["open"])
        assert seen["portal"].get(portal, 0) == 0, "two pages at once for one portal"
        seen["portal"][portal] = 1
        if not any(v is srv.browser._view for v in seen["views"]):  # (held: a freed one's id is given out again)
            seen["views"].append(srv.browser._view)
        await asyncio.sleep(0.1)
        seen["portal"][portal] = 0
        seen["open"] -= 1
        return ["<html></html>"]

    async def wait(board):
        await asyncio.sleep(0.15)
        seen["events"].append("plain answered")

    serve(monkeypatch, {"plain": [job("plain", 1)]}, wait)
    monkeypatch.setattr(srv.browser, "frames_html", frames)
    return seen


def test_browser_boards_are_read_beside_the_other_searches_three_tabs_at_most(srv, job_apply_home, monkeypatch):
    seen = browser_boards(job_apply_home, monkeypatch, srv, "One", "Two", "Three", "Four", "Five", "Six")
    out = asyncio.run(srv.search_company_jobs("field service", location="AZ"))
    assert seen["most"] == 3 and len(seen["views"]) == 6  # (each in a view of its own, so none waits on another's)
    assert seen["events"].index("page one") < seen["events"].index("plain answered")
    assert [r["company"] for r in out["results"]] == ["Plain"] and out["errors"] == {}


def test_browser_boards_take_one_tab_while_a_job_is_going(srv, job_apply_home, monkeypatch):
    seen = browser_boards(job_apply_home, monkeypatch, srv, "One", "Two", "Three")
    monkeypatch.setattr(srv, "_jobs_going", lambda: True)
    asyncio.run(srv.search_company_jobs("field service", location="AZ"))
    assert seen["most"] == 1 and len([e for e in seen["events"] if e.startswith("page")]) == 3


def test_stopping_a_search_ends_its_browser_pages(srv, job_apply_home, monkeypatch):
    seen = browser_boards(job_apply_home, monkeypatch, srv, "One", "Two", "Three", "Four")

    async def go():
        task = asyncio.create_task(srv.search_company_jobs("field service", location="AZ"))
        await until(lambda: seen["events"])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        asked = len(seen["events"])
        await asyncio.sleep(0.4)
        assert len(seen["events"]) == asked

    asyncio.run(go())


def failing(monkeypatch, boards: dict[str, list[dict]], down: set[str]) -> None:
    """Greenhouse boards answered from `boards`; one named in `down` answers 503 (read when asked)."""
    async def handler(request: httpx.Request) -> httpx.Response:
        board = request.url.path.split("/")[3]
        return httpx.Response(503) if board in down else httpx.Response(200, json={"jobs": boards[board]})

    monkeypatch.setattr(search_module, "_plain_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)


def test_a_failed_search_keeps_the_employers_openings_for_a_week_and_says_since_when(srv, job_apply_home,
                                                                                     monkeypatch):
    employers(job_apply_home, "alpha", "bravo")
    down: set[str] = set()
    failing(monkeypatch, {"alpha": [job("alpha", 1)], "bravo": [job("bravo", 2, "Equipment Technician")]}, down)
    desk = Desk(srv)
    desk.fetch = reader([])
    asyncio.run(desk.find_jobs())
    first = desk.search["at"]
    before = {r["company"]: r for r in desk.listings}
    assert set(before) == {"Alpha", "Bravo"} and not any("as_of" in r for r in desk.listings)

    down.add("bravo")
    asyncio.run(desk.find_jobs())
    kept = {r["company"]: r for r in desk.listings}
    assert set(kept) == {"Alpha", "Bravo"} and "as_of" not in kept["Alpha"]
    assert first - 5 < kept["Bravo"]["as_of"] <= first  # (when its employer answered, in that search)
    first = kept["Bravo"]["as_of"]
    assert kept["Bravo"]["fit"]["score"] == before["Bravo"]["fit"]["score"] and "Bravo" in desk.search["errors"]
    assert next(r for r in desk.state()["listings"] if r["company"] == "Bravo")["as_of"] == first
    saved = json.loads((job_apply_home / "recommendations.json").read_text(encoding="utf-8"))
    assert {r["company"]: r.get("as_of") for r in saved["results"]} == {"Alpha": None, "Bravo": first}

    # a week after the last answer, they go; still counted from that answer, not from the last failed search
    next(r for r in desk.listings if r["company"] == "Bravo")["as_of"] = time.time() - 8 * 86400
    asyncio.run(desk.find_jobs())
    assert [r["company"] for r in desk.listings] == ["Alpha"]


@pytest.mark.parametrize("change", ["answers in full", "other titles or places"])
def test_kept_openings_go_when_the_site_answers_or_the_search_changes(srv, job_apply_home, monkeypatch, change):
    employers(job_apply_home, "bravo")
    boards = {"bravo": [job("bravo", 2, "Equipment Technician")]}
    down: set[str] = set()
    failing(monkeypatch, boards, down)
    desk = Desk(srv)
    desk.fetch = reader([])
    asyncio.run(desk.find_jobs())
    down.add("bravo")
    if change == "answers in full":
        asyncio.run(desk.find_jobs())
        assert desk.listings[0]["as_of"]
        down.clear()
        boards["bravo"] = []
    else:
        for row in desk.listings:
            row["seen_for"] = ["something else", "AZ"]
    asyncio.run(desk.find_jobs())
    assert desk.listings == []


@pytest.mark.parametrize("most,expected", [(3, ["1", "2", "7"]), (4, ["1", "2", "3", "7"])])
def test_where_more_would_be_preselected_than_are_read_each_employers_best_is_read_then_the_best_of_the_rest(
        job_apply_home, monkeypatch, most, expected):
    employers(job_apply_home, "alpha", "charlie")
    monkeypatch.setattr(recommend_module, "READ_AT_MOST", most)
    strong, weaker = "Field Service Engineer", "Equipment Technician"
    boards = {"alpha": [job("alpha", 1, strong), job("alpha", 2, strong + " II"), job("alpha", 3, strong + " III")],
              "charlie": [job("charlie", 7, weaker), job("charlie", 8, weaker + " II")]}

    async def wait(board):
        return None

    serve(monkeypatch, boards, wait)
    read: list[str] = []
    from job_apply import server

    async def search(query, location, limit):
        return await server.search_company_jobs(query, location=location, limit_per_company=limit)

    asyncio.run(recommend(Profile.load(), search, read_postings=0, fetch=reader(read)))
    assert sorted(u.rsplit("/", 1)[-1] for u in read) == expected


# ----------------------------------------------------------------- the review of the search package


def test_two_employers_on_one_portal_are_never_read_at_once(srv, job_apply_home, monkeypatch):
    """The lock was keyed on each employer's own search, so Nikon's and Ultra Clean's boards on UKG's one host were
    open together."""
    (job_apply_home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": n, "search": {"ukg": f"https://recruiting2.ultipro.com/{n.upper()}/JobBoard/b0a4d/"}}
        for n in ("Aaa", "Bbb")]}), encoding="utf-8")
    seen = {"open": 0, "most": 0}

    async def capture(url, *a, **k):
        seen["open"] += 1
        seen["most"] = max(seen["most"], seen["open"])
        await asyncio.sleep(0.1)
        seen["open"] -= 1
        raise RuntimeError("no board here")

    monkeypatch.setattr(srv.browser, "capture_json", capture)
    asyncio.run(srv.search_company_jobs("field service", location="AZ"))
    assert seen["most"] == 1


def kept_rows(desk, n: int, host: str = "boards.greenhouse.io") -> list[str]:
    urls = [f"https://{host}/alpha/jobs/{i}" for i in range(n)]
    desk.listings = [{"url": u, "title": "Field Service Engineer", "company": "Alpha", "posting_kept": True,
                      "read_plain": True, "fit": _fit(80)} for u in urls]
    return urls


async def press_apply(desk, urls):
    await desk.start(port=0, open_browser=False)
    try:
        h = {"x-desk-token": desk.token}
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", timeout=20, trust_env=False) as c:
            return (await c.post("/api/apply", headers=h, json={"urls": urls})).json()
    finally:
        await desk.stop()


async def turn(desk, url: str, opened: list[int]):
    """The queue's turn for the job of `url`: its pass, up to where its page would be opened."""
    job_id = desk.srv.tracker().find_by_url(url)["id"]
    run = desk.applier.runs[job_id]

    async def open_(r, fresh=False):
        opened.append(r.job_id)
        return False

    desk.applier._open = open_
    await desk.applier._drive(run)
    return run


def test_apply_asks_nothing_and_each_job_is_read_again_at_its_own_turn(srv, job_apply_home, monkeypatch):
    """Apply read every kept opening before it queued any: unpaced, back to back, and nothing said meanwhile."""
    desk = _idle_desk(srv)
    urls = kept_rows(desk, 12, "careers.example.com")
    asked: list[float] = []

    async def fetch(u):
        asked.append(time.monotonic())
        return Posting(url=u, title="Field Service Engineer", description=TEXT * 2)

    desk.fetch = fetch
    out = asyncio.run(press_apply(desk, urls))
    assert len(out["queued"]) == 12 and asked == []
    monkeypatch.setattr(search_module, "SITE_PAUSE", 0.3)
    search_module._SITES.clear()
    search_module.paced_site(urls[0])
    opened: list[int] = []

    async def go():
        for u in urls[:3]:
            await turn(desk, u, opened)

    asyncio.run(go())
    assert len(asked) == 3 == len(opened) and min(b - a for a, b in zip(asked, asked[1:])) >= 0.25  # (its pace)
    assert "posting_kept" not in desk.listings[0] and desk.listings[0]["posting"]["description"]


@pytest.mark.parametrize("field", ["as_of", "posting_kept"])
def test_a_job_whose_posting_is_gone_is_skipped_at_its_turn_and_taken_off_the_list(srv, job_apply_home, field):
    desk = _idle_desk(srv)
    url = "https://boards.greenhouse.io/alpha/jobs/1"
    desk.listings = [{"url": url, "title": "Field Service Engineer", "company": "Alpha", field: time.time() - 3600,
                      "read_plain": True, "fit": _fit(80)}]

    async def fetch(u):
        raise FetchError(f"HTTP 404 from {u}", status=404)

    desk.fetch = fetch
    assert len(asyncio.run(press_apply(desk, [url]))["queued"]) == 1
    opened: list[int] = []
    run = asyncio.run(turn(desk, url, opened))
    assert run.status == "skipped" and "no longer posts it" in run.reason and opened == [] and desk.listings == []


@pytest.mark.parametrize("status", [403, 429])
def test_a_site_that_refuses_the_reading_is_not_asked_again_for_the_next_job(srv, job_apply_home, status):
    desk = _idle_desk(srv)
    urls = kept_rows(desk, 3, "careers.example.com")
    asked: list[str] = []

    async def fetch(u):
        asked.append(u)
        raise FetchError(f"HTTP {status} from {u}", status=status)

    desk.fetch = fetch
    asyncio.run(press_apply(desk, urls))
    opened: list[int] = []

    async def go():
        for u in urls:
            await turn(desk, u, opened)

    asyncio.run(go())
    assert len(asked) == 1 and len(opened) == 3  # (each still goes on: its page shows itself)


def test_a_second_search_shows_the_openings_already_read_before_it_reads_anything(job_apply_home, monkeypatch):
    """They were listed unread, so held: most of an employer's openings left the Recommended tab until the end."""
    employers(job_apply_home, "alpha")
    serve(monkeypatch, {"alpha": [job("alpha", i, f"Field Service Engineer {i}") for i in range(4)]},
          lambda board: asyncio.sleep(0))
    calls: list[str] = []

    def client(*a):
        async def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, json={"id": 1, "title": "Field Service Engineer", "content": TEXT,
                                             "absolute_url": str(request.url), "location": {"name": "Phoenix, AZ"}})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(recommend_module, "reading_client", client)
    from job_apply import server

    async def search(query, location, limit):
        return await server.search_company_jobs(query, location=location, limit_per_company=limit)

    seen: list[list[bool]] = []

    def progress(said):
        seen.append([r["fit"]["recommended"] for r in said.rows()])

    asyncio.run(recommend(Profile.load(), search, read_postings=0))
    assert len(calls) == 4
    calls.clear()
    asyncio.run(recommend(Profile.load(), search, read_postings=0, on_progress=progress))
    assert calls == [] and next(x for x in seen if x) == [True] * 4


def test_an_opening_not_read_yet_shows_the_posting_the_list_had(srv, job_apply_home, monkeypatch):
    """Its kept text more than a week old (or none kept): it stays as it was until it's read again."""
    employers(job_apply_home, "alpha", "slow")
    gate: dict = {}

    async def wait(board):
        if board == "slow" and "slow" in gate:
            await gate["slow"].wait()

    serve(monkeypatch, {"alpha": [job("alpha", 1)], "slow": [job("slow", 2)]}, wait)
    desk = Desk(srv)
    read: list[str] = []
    desk.fetch = reader(read)
    asyncio.run(desk.find_jobs())
    assert all(r["fit"]["recommended"] for r in desk.listings)

    async def held(u):
        await asyncio.Event().wait()

    desk.fetch = held

    async def go():
        gate["slow"] = asyncio.Event()
        task = asyncio.create_task(desk.find_jobs())
        desk._search_task = task
        await until(lambda: desk.search.get("looked") == 1)
        alpha = next(r for r in desk.listings if r["company"] == "Alpha")
        assert alpha["posting"]["description"] and alpha["fit"]["recommended"]
        assert await desk.stop_search()
        assert all(r["fit"]["recommended"] for r in desk.listings)

    asyncio.run(go())


def gated(monkeypatch, boards, down: set[str], gates: dict):
    async def handler(request: httpx.Request) -> httpx.Response:
        board = request.url.path.split("/")[3]
        if board in gates:
            await gates[board].wait()
        return httpx.Response(403) if board in down else httpx.Response(200, json={"jobs": boards[board]})

    monkeypatch.setattr(search_module, "_plain_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def stop_midway(desk, gates, held: str, check) -> None:
    gates[held] = asyncio.Event()
    desk._search_task = asyncio.create_task(desk.find_jobs())
    await until(check)
    await desk.stop_search()
    gates.clear()


def two_employers(srv, home, monkeypatch):
    employers(home, "alpha", "bravo")
    boards = {"alpha": [job("alpha", 1)], "bravo": [job("bravo", 2)]}
    down: set[str] = set()
    gates: dict = {}
    gated(monkeypatch, boards, down, gates)
    desk = Desk(srv)
    desk.fetch = reader([])
    return desk, boards, down, gates


def test_a_profile_saved_broken_while_a_search_runs_doesnt_leave_it_searching(srv, job_apply_home, monkeypatch):
    desk, _boards, _down, gates = two_employers(srv, job_apply_home, monkeypatch)
    profile = job_apply_home / "profile.yaml"
    good = profile.read_text(encoding="utf-8")
    asyncio.run(desk.find_jobs())  # (an earlier search of the same titles: its openings are looked at to keep)

    async def go():
        gates["alpha"], gates["bravo"] = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(desk.find_jobs())
        await asyncio.sleep(0.2)
        profile.write_text(good + "\n  bad: [unclosed", encoding="utf-8")
        gates["alpha"].set()
        await asyncio.sleep(1.3)
        gates["bravo"].set()
        await task

    asyncio.run(go())
    assert desk.search["status"] == "done" and len(desk.listings) == 2


def test_openings_of_a_stopped_search_are_kept_as_of_the_day_their_employer_answered(srv, job_apply_home,
                                                                                     monkeypatch):
    desk, boards, down, gates = two_employers(srv, job_apply_home, monkeypatch)
    asyncio.run(desk.find_jobs())
    desk.search["at"] = time.time() - 8 * 86400
    for row in desk.listings:
        row["seen_at"] = desk.search["at"]
    boards["alpha"].append(job("alpha", 5))
    asyncio.run(stop_midway(desk, gates, "bravo", lambda: any(r["url"].endswith("/5") for r in desk.listings)))
    down.add("alpha")
    asyncio.run(desk.find_jobs())
    alpha = [r for r in desk.listings if r["company"] == "Alpha"]
    assert len(alpha) == 2 and all(time.time() - r["as_of"] < 60 for r in alpha)


def test_openings_of_other_titles_never_pass_as_the_new_searchs_after_a_stop(srv, job_apply_home, monkeypatch):
    desk, boards, down, gates = two_employers(srv, job_apply_home, monkeypatch)
    boards["alpha"].append(job("alpha", 3, "Payroll Clerk"))

    def titles(*t):
        profile = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
        profile["preferences"]["titles"] = list(t)
        (job_apply_home / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")

    titles("field service")
    asyncio.run(desk.find_jobs())
    titles("payroll clerk")
    asyncio.run(stop_midway(desk, gates, "bravo", lambda: any(r["title"] == "Payroll Clerk" for r in desk.listings)))
    down.add("bravo")
    asyncio.run(desk.find_jobs())
    assert not [r for r in desk.listings if r["company"] == "Bravo"]


def test_an_opening_found_gone_while_a_search_runs_doesnt_come_back(srv, job_apply_home, monkeypatch):
    desk, _boards, down, gates = two_employers(srv, job_apply_home, monkeypatch)
    asyncio.run(desk.find_jobs())
    down.add("alpha")

    async def gone(u):
        raise FetchError("HTTP 404", status=404)

    async def go():
        gates["bravo"] = asyncio.Event()
        desk._search_task = asyncio.create_task(desk.find_jobs())
        await until(lambda: any(r.get("as_of") for r in desk.listings))
        url = next(r["url"] for r in desk.listings if r["company"] == "Alpha")
        job_id = desk.srv.tracker().upsert({"url": url, "title": "Field Service Engineer"})[0]["id"]
        desk.fetch = gone
        assert await desk.still_posted(job_id)
        gates["bravo"].set()
        await desk._search_task

    asyncio.run(go())
    assert [r["company"] for r in desk.listings] == ["Bravo"]


@pytest.mark.parametrize("why, location, text, said", [
    ("elsewhere", "Austin, TX", TEXT, "the posting says it's in Austin, TX"),
    ("no text", "", "Menu Careers About", "the posting's text couldn't be read")])
def test_an_opening_held_last_time_stays_held_while_the_next_search_runs_and_after_a_stop(
        srv, job_apply_home, monkeypatch, why, location, text, said):
    """Its last posting was scored and never held, so one in another town was recommended until it was read again."""
    desk, boards, _down, gates = two_employers(srv, job_apply_home, monkeypatch)
    boards["alpha"] = [job("alpha", 1, where="" if why == "elsewhere" else "Phoenix, AZ")]

    async def fetch(u):
        return Posting(url=u, location=location, description=text)

    desk.fetch = fetch
    asyncio.run(desk.find_jobs())

    def alpha():
        return next(r for r in desk.listings if r["company"] == "Alpha")["fit"]

    assert not alpha()["recommended"] and said in alpha()["concerns"][-1]
    seen = []

    async def never(u):
        await asyncio.Event().wait()

    desk.fetch = never
    asyncio.run(stop_midway(desk, gates, "bravo", lambda: desk.search.get("looked") == 1
                            and not seen.append(alpha())))  # type: ignore[func-returns-value]
    for fit in (seen[-1], alpha()):
        assert not fit["recommended"] and [c for c in fit["concerns"] if said in c], fit


@pytest.mark.parametrize("way", ["the browser", "the employer's own page"])
def test_a_404_says_gone_only_where_that_address_gave_the_posting_before(srv, job_apply_home, monkeypatch, way):
    """An address that never answers a plain request (its page is drawn by script) is no sign its job is gone."""
    employers(job_apply_home, "alpha")
    serve(monkeypatch, {"alpha": [job("alpha", 1)]}, lambda board: asyncio.sleep(0))
    if way == "the employer's own page":
        plain = search_module.Listing.to_dict
        monkeypatch.setattr(search_module.Listing, "to_dict",
                            lambda self: {**plain(self), "company_url": "https://careers.example.com/own/1"})
    asked: list[str] = []

    def client(*a):
        async def handler(request):
            asked.append(str(request.url))
            if request.url.host == "careers.example.com":
                return httpx.Response(200, text=f"<html><title>Field Service Engineer</title><main><h1>Field Service "
                                                f"Engineer</h1><p>{TEXT}</p></main></html>")
            return httpx.Response(404)
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(recommend_module, "reading_client", client)
    monkeypatch.setattr(postings, "reading_client", client)
    desk = _idle_desk(srv)

    async def hard(u):
        return Posting(url=u, title="Field Service Engineer", location="Phoenix, AZ", description=TEXT)

    monkeypatch.setattr(desk, "read_in_browser", hard)
    for _ in range(2):  # (the second search's text is the one kept)
        asyncio.run(desk.find_jobs())
    row = desk.listings[0]
    assert row["posting_kept"] and "read_plain" not in row
    url = row["url"]
    asyncio.run(press_apply(desk, [url]))
    asked.clear()
    opened: list[int] = []
    run = asyncio.run(turn(desk, url, opened))
    assert opened and run.status != "skipped" and len(desk.listings) == 1 and asked == []


def test_a_posting_a_plain_read_gave_is_known_as_such_in_the_next_search_too(srv, job_apply_home, monkeypatch):
    employers(job_apply_home, "alpha")
    serve(monkeypatch, {"alpha": [job("alpha", 1)]}, lambda board: asyncio.sleep(0))

    def client(*a):
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            "id": 1, "title": "Field Service Engineer", "content": TEXT, "absolute_url": str(request.url),
            "location": {"name": "Phoenix, AZ"}})))

    monkeypatch.setattr(recommend_module, "reading_client", client)
    desk = _idle_desk(srv)
    for kept in (None, True):
        asyncio.run(desk.find_jobs())
        assert desk.listings[0].get("posting_kept") is kept and desk.listings[0]["read_plain"] is True


def test_the_miles_searched_change_only_with_the_searchs_own_answers(srv, job_apply_home, monkeypatch):
    """A search for 50 miles stopped before any answer said the list was searched at 50, and no longer said to press
    Find jobs to look farther than its 10."""
    desk, _boards, _down, gates = two_employers(srv, job_apply_home, monkeypatch)
    desk.within_miles = 10
    asyncio.run(desk.find_jobs())
    assert desk.search["miles"] == 10
    desk.within_miles = 50

    async def stopped_before_any_answer():
        gates["alpha"], gates["bravo"] = asyncio.Event(), asyncio.Event()
        desk._search_task = asyncio.create_task(desk.find_jobs())
        await until(lambda: desk.search.get("of") == 2)
        await desk.stop_search()
        gates.clear()

    asyncio.run(stopped_before_any_answer())
    assert desk.search["miles"] == 10
    # (one of the two answered: the other's openings are still those within 10)
    asyncio.run(stop_midway(desk, gates, "bravo", lambda: desk.search.get("looked") == 1))
    assert desk.search["miles"] == 10
    asyncio.run(desk.find_jobs())
    assert desk.search["miles"] == 50
    assert json.loads((job_apply_home / "recommendations.json").read_text(encoding="utf-8"))["miles"] == 50
    desk.within_miles = 25  # (a shorter one: from its first answer on, some are only searched that far)
    asyncio.run(stop_midway(desk, gates, "bravo", lambda: desk.search.get("looked") == 1))
    assert desk.search["miles"] == 25


def test_an_eightfold_site_that_answered_and_then_refused_isnt_asked_again_in_the_browser(srv, monkeypatch):
    """Its openings were in hand: the browser asked the site that had refused, and listed the same opening twice."""
    company = {"name": "Eight Co", "search": {"eightfold": {"host": "careers.example.com", "domain": "example.com"}}}
    monkeypatch.setattr(srv, "load_companies", lambda *a, **kw: [company])
    row = {"name": "Field Service Engineer", "id": 1, "locations": ["Phoenix, AZ"]}
    asked: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["query"])
        return (httpx.Response(200, json={"data": {"count": 1, "positions": [row]}}) if len(asked) == 1
                else httpx.Response(403))

    async def capture(url, *a, **kw):
        asked.append(url)
        return {"data": {"count": 1, "positions": [row]}}

    monkeypatch.setattr(search_module, "_plain_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(srv.browser, "capture_json", capture)
    out = asyncio.run(srv.search_company_jobs("field service | customer engineer | technician", location="Phoenix, AZ"))
    assert asked == ["field service", "customer engineer"] and len(out["results"]) == 1
    assert "the site refused" in out["errors"]["Eight Co"]


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_longer_distance_than_the_search_asked_for_says_to_search_again(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.within_miles = 10
    desk.search.update(status="done", at=time.time(), miles=10)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await page.wait_for_function("() => document.querySelector('#searched').innerText.includes('Searched')")
                assert "farther" not in await page.inner_text("#searched")
                desk.within_miles = 50
                await page.wait_for_function(
                    "() => document.querySelector('#searched').innerText.includes('look farther than 10 miles')")
                await browser.close()
        finally:
            await desk.stop()

    asyncio.run(go())


# ------------------------------------------------- an employer whose site refused the search

def refusing(monkeypatch, status: int = 403) -> list[str]:
    """A search whose one employer lists an opening for the first title and refuses the second."""
    company = {"name": "Eight Co", "search": {"eightfold": {"host": "careers.example.com", "domain": "example.com"}}}
    asked: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["query"])
        return (httpx.Response(200, json={"data": {"count": 1, "positions": [
            {"name": "Field Service Engineer", "id": 1, "locations": ["Phoenix, AZ"]}]}}) if len(asked) == 1
                else httpx.Response(status))

    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    monkeypatch.setattr(search_module, "load_companies", lambda *a, **kw: [company])
    monkeypatch.setattr(search_module, "_plain_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return asked


@pytest.mark.parametrize("status", [401, 403, 429])
def test_no_posting_is_read_of_an_employer_whose_site_refused_the_search(srv, job_apply_home, monkeypatch, status):
    """Its other titles weren't asked for, but its postings were read all the same, twenty of them, and one more in the
    desk's browser."""
    refusing(monkeypatch, status)
    monkeypatch.setattr(srv, "load_companies", search_module.load_companies)
    read: list[str] = []

    async def hard(url):
        read.append(f"browser {url}")
        raise RuntimeError("not read")

    async def search(query, location, limit):
        return await srv.search_company_jobs(query, location=location, limit_per_company=limit)

    async def refused(url):
        read.append(url)
        raise FetchError(f"HTTP {status} from {url}", status=status)

    for fetch in (refused, reader(read)):
        out = asyncio.run(recommend(Profile.load(), search, fetch=fetch, fetch_hard=hard))
        assert [r["title"] for r in out["results"]] == ["Field Service Engineer"] and read == []
        assert not out["results"][0]["fit"]["recommended"]
        assert any("not read yet" in c for c in out["results"][0]["fit"]["concerns"])
        refusing(monkeypatch, status)
        monkeypatch.setattr(srv, "load_companies", search_module.load_companies)


def test_postings_of_a_site_that_answers_only_the_browser_are_read(srv, job_apply_home, monkeypatch):
    company = {"name": "Eight Co", "search": {"eightfold": {"host": "careers.example.com", "domain": "example.com"}}}
    monkeypatch.setattr(srv, "load_companies", lambda *a, **kw: [company])
    monkeypatch.setattr(search_module, "_plain_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(403))))

    async def capture(url, *a, **kw):
        return {"data": {"count": 1, "positions": [
            {"name": "Field Service Engineer", "id": 1, "locations": ["Phoenix, AZ"]}]}}

    async def search(query, location, limit):
        return await srv.search_company_jobs(query, location=location, limit_per_company=limit)

    monkeypatch.setattr(srv.browser, "capture_json", capture)
    read: list[str] = []
    out = asyncio.run(recommend(Profile.load(), search, fetch=reader(read)))
    assert len(read) == 1 and out["results"][0]["fit"]["recommended"]


@pytest.mark.parametrize("refused", ["the search", "a job's turn"])
def test_a_site_that_refused_is_not_asked_at_a_jobs_turn_within_the_hour(srv, job_apply_home, monkeypatch, refused):
    """A search's refusal wasn't remembered, so the first job's turn asked the site again; and a refusal at a job's turn
    was forgotten as soon as another search began."""
    desk, boards, down, gates = two_employers(srv, job_apply_home, monkeypatch)
    desk.applier.start = lambda: None  # (its queue isn't worked)
    asyncio.run(desk.find_jobs())
    alpha = next(r for r in desk.listings if r["company"] == "Alpha")
    alpha.update(as_of=time.time(), read_plain=True)
    asyncio.run(press_apply(desk, [alpha["url"]]))
    job_id = srv.tracker().find_by_url(alpha["url"])["id"]
    asked: list[str] = []

    async def refuses(url):
        asked.append(url)
        raise FetchError(f"HTTP 403 from {url}", status=403)

    async def go():
        if refused == "the search":
            down.add("alpha")
        else:
            desk.fetch = refuses
            assert not await desk.still_posted(job_id) and asked == [alpha["url"]]
            asked.clear()
        desk.fetch = reader([])
        await desk.find_jobs()
        desk.listings = [{**alpha}]
        desk.fetch = refuses
        assert not await desk.still_posted(job_id)
        assert asked == []
    asyncio.run(go())


# ------------------------------------------------- what an opening's address gives at its job's turn

CAREERS_HOME = ("<html><head><title>Careers at Alpha</title></head><body><main><h1>Find your next job</h1><p>"
                + "We would love to hear from you, wherever you are and whatever you do. " * 8
                + "</p><p>Payroll Manager, Tulsa, OK <a href='/jobs/999/apply'>Apply now</a></p></main></body></html>")
FILLED = CAREERS_HOME.replace("Find your next job", "Sorry, this position has been filled")
THERE = (f"<html><head><title>Field Service Engineer</title></head><body><main><h1>Field Service Engineer</h1>"
         f"<p>{TEXT}</p><a href='/jobs/1/apply'>Apply now</a></main></body></html>")


APPLY_1 = "https://careers.example.com/jobs/1/apply"


def one_opening(srv, monkeypatch, url: str, answer):
    """A desk whose one opening, kept from an earlier search, is read by plain requests that `answer` answers."""
    monkeypatch.setattr(recommend_module, "reading_client", lambda *a: httpx.AsyncClient(
        transport=httpx.MockTransport(answer), follow_redirects=True))
    desk = _idle_desk(srv)

    async def fetch(address):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await postings.fetch_posting(address, client=client)
    desk.fetch = fetch
    desk.listings = [{"url": url, "title": "Field Service Engineer", "company": "Alpha", "location": "Phoenix, AZ",
                      "posting_kept": True, "read_plain": True, "title_match": True, "fit": _fit(80),
                      "posting": {"title": "Field Service Engineer", "location": "Phoenix, AZ", "description": TEXT,
                                  "seen": {"apply": APPLY_1, "others": False, "landed": url}}}]
    desk.search.update(location="Phoenix, AZ")
    return desk


NO_LONGER = "This job is no longer available."
ONLY_ANOTHERS = "its page no longer has its own Apply, only another job's"
OTHER = THERE.replace("Field Service Engineer", "Payroll Manager").replace("/jobs/1/", "/jobs/999/")
SIMILAR = "<h2>Similar jobs</h2><p>Payroll Manager <a href='/jobs/999/apply'>Apply now</a></p>"
CLOSED = THERE.replace("<a href='/jobs/1/apply'>Apply now</a>", f"<p>{NO_LONGER}</p>{SIMILAR}")
STRUCTURED = "<script type='application/ld+json'>" + json.dumps({
    "@context": "https://schema.org", "@type": "JobPosting", "title": "Field Service Engineer", "description": TEXT}
    ) + "</script></head>"
FAQ = "<p>How will I hear back? You will get an email letting you know the position has been filled.</p></footer>"
DOWN = "<title>Down for maintenance</title><h1>We'll be back soon</h1><p>Please try again later.</p>"
# what the address of an opening ("/jobs/1", listed as a Field Service Engineer) answers at its job's turn: where it
# sends first, the page, and what becomes of the job
SHOWS = {
    "the careers home": ("/careers", CAREERS_HOME, "its address now opens another page, \u201cCareers at Alpha\u201d"),
    "another job": ("/jobs/999", OTHER, "another page, \u201cPayroll Manager\u201d"),
    "another job whose title holds this one's": (
        "/jobs/999", THERE.replace("Field Service Engineer", "Senior Field Service Engineer II"), "another page"),
    "another opening of the same title": ("/jobs/999", THERE, "another page"),
    "another job's form": ("/jobs/999/apply", "<title>Payroll Manager</title><form><input></form>", "another page"),
    "another job at the same address": ("", OTHER, "its page is now titled \u201cPayroll Manager\u201d"),
    "a list of jobs at the same address": ("", CAREERS_HOME, "its page is now titled"),
    "closed, its description still structured": ("", CLOSED.replace("</head>", STRUCTURED), ONLY_ANOTHERS),
    # (whatever words say it, or none)
    "closed in other words, beside another job": ("", CLOSED.replace(NO_LONGER, "We have hired someone."),
                                                  ONLY_ANOTHERS),
    "nothing said, beside another job": ("", CLOSED.replace(NO_LONGER, ""), ONLY_ANOTHERS),
    "another job at the same address, its title longer": ("", OTHER.replace(
        "Payroll Manager", "Senior Field Service Engineer Manager"), ONLY_ANOTHERS),
    "filled": ("", FILLED, "gone"),
    "closed, beside another job": ("", CLOSED, "gone"),
    "filled, in a few words": ("", "<title>Field Service Engineer</title><p>Sorry, this position has been filled.</p>"
                               + SIMILAR, "gone"),
    "a page of its own under it": ("/jobs/1/field-service-engineer?ref=1", THERE, "opened"),
    "its own page in another language's folder": ("/en-us/jobs/1?utm_source=x", THERE, "opened"),
    # (what stands on an open posting's page too: its own Apply is there)
    "the posting, a hidden note that it closed": (
        "", THERE.replace("<h1>", "<div class='d-none'>This job is no longer available.</div><h1>"), "opened"),
    "the posting, a question answered under it": ("", THERE.replace("</main>", "</main><footer>" + FAQ), "opened"),
    "the posting, its description structured, a question answered under it": (
        "", THERE.replace("</main>", "</main><footer>" + FAQ).replace("</head>", STRUCTURED), "opened"),
    "the posting, another job's teaser": ("", THERE.replace("</main>", "</main>" + SIMILAR + "<p>This position is "
                                          "responsible for ensuring the store is closed and secured.</p>"), "opened"),
    "the posting, its Apply link another each time": ("", THERE.replace(
        "/jobs/1/apply", "/apply?job=1&session=8f2c"), "opened"),
    "the site down for maintenance": ("/maintenance", DOWN, "opened"),  # (its own opening says so, and tries again)
    "the site down for maintenance, at another address": ("/sorry", DOWN, "opened"),
    "a page with nothing on it": ("", "<title>Just a moment</title><p>Checking your browser.</p>", "opened"),
}


def at_its_turn(srv, monkeypatch, desk, url):
    opened: list[int] = []
    asyncio.run(press_apply(desk, [url]))
    return asyncio.run(turn(desk, url, opened)), opened


@pytest.mark.parametrize("now", list(SHOWS))
def test_an_address_that_no_longer_shows_the_job_never_opens_another_jobs_form(srv, job_apply_home, monkeypatch, now):
    """The address of a posting closed since sent to another job, or said it's filled beside another's Apply: the desk
    opened that, filled its form, and with Submit for me sent it as this job's."""
    url = "https://careers.example.com/jobs/1"
    to, page, end = SHOWS[now]

    def answer(request: httpx.Request) -> httpx.Response:
        return (httpx.Response(302, headers={"Location": to}) if to and request.url.path == "/jobs/1"
                else httpx.Response(200, text=page))

    desk = one_opening(srv, monkeypatch, url, answer)
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert "999" not in json.dumps(desk.listings) and "999" not in str(srv.tracker().find_by_url(url))
    if end == "opened":
        assert opened == [run.job_id]
    elif end == "gone":
        assert (run.status, opened, desk.listings) == ("skipped", [], []) and "Its page says \u201c" in run.reason
    else:
        assert (run.status, run.code, opened) == ("needs_you", "posting_changed", []) and end in run.reason
        assert TEXT[:60] in desk.listings[0]["posting"]["description"]  # (its own words, still)
        desk.applier.resume(run.job_id)  # (only their own Carry on goes past it)
        asyncio.run(turn(desk, url, opened))
        assert opened == [run.job_id]


def test_a_page_titled_as_it_was_when_last_read_is_still_the_posting(srv, job_apply_home, monkeypatch):
    """A site that titles each page with its own name, never the job's, isn't stopped at for it."""
    url = "https://careers.example.com/jobs/1"
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=THERE.replace(
        "<title>Field Service Engineer", "<title>Alpha Careers")))
    desk.listings[0]["posting"]["title"] = "Alpha Careers"
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [run.job_id]


def test_reading_a_posting_again_keeps_where_it_is_applied_to(srv, job_apply_home, monkeypatch):
    """The page's first Apply was put on the opening, and the next Apply saved it as the job's own."""
    url = "https://careers.example.com/jobs/1"
    page = THERE.replace("<a href='/jobs/1/apply'>", "<a href='/jobs/1/apply-now'>")
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=page))
    desk.listings[0]["posting"]["apply_url"] = "https://careers.example.com/jobs/1/form"
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [run.job_id]
    assert desk.listings[0]["posting"]["apply_url"] == "https://careers.example.com/jobs/1/form"
    asyncio.run(press_apply(desk, [url]))
    assert srv.tracker().find_by_url(url)["apply_url"] == "https://careers.example.com/jobs/1/form"


@pytest.mark.parametrize("asked, landed, another", [
    # another job's: iCIMS' addresses, a slug or a word at the end, a query's number, the old number passed on
    ("/jobs/1234/job", "/jobs/999/job", True), ("/jobs/1234/job", "/jobs/999/field-engineer/job", True),
    ("/jobs/1234/field-engineer", "/jobs/999/field-engineer", True), ("/jobs/1234/view", "/jobs/999/view", True),
    ("/ex/2/jobdetail.ftl?job=1234", "/ex/2/jobdetail.ftl?job=999", True),
    ("/jobs/1234", "/jobs/999?from=1234", True), ("/jobs/field-engineer", "/jobs/payroll-manager", True),
    ("/jobs/1234", "/careers", True),
    # the same job's, written otherwise
    ("/jobs/1234/job", "/jobs/1234/field-engineer/job?mode=view", False),
    ("/jobs/1234?utm_source=x", "/jobs/1234", False),
    ("/jobs/1234?lang=en-us", "/jobs/1234", False), ("/job/790298", "/job/790298-field-engineer", False),
    ("/job/790298", "/careers?pid=790298", False), ("/job/Field-Engineer/123-en_US", "/job/Field-Engineer/123/", False),
    ("/job/R123/Field-Engineer", "/job/R123/Field-Service-Engineer", False),
    ("/job/Phoenix-Engineer-AZ-85001/12345/", "/job/Phoenix-Field-Engineer-AZ-85001/12345/", False),
    ("/job/Field Engineer", "/job/Field%20Engineer", False), ("/job/1/f\u00fcr", "/job/1/f%C3%BCr", False),
    ("/JobDetail.aspx?id=1234", "/jobs/1234/field-engineer", False)])
def test_an_address_that_now_opens_another_job_is_known_by_the_numbers_in_it(asked, landed, another):
    """Only the last part of the address was looked at: "job" on every iCIMS address."""
    site = "https://careers.example.com"
    assert postings.moved(Posting(url=site + asked, seen={"landed": site + landed})) is another


def test_an_opening_whose_address_sent_there_at_the_search_too_is_not_stopped_at(srv, job_apply_home, monkeypatch):
    url = "https://careers.example.com/careers/alpha/jobs/1?page=2"

    def answer(request: httpx.Request) -> httpx.Response:
        return (httpx.Response(302, headers={"Location": "/careers/alpha/jobs/1"}) if request.url.query
                else httpx.Response(200, text=THERE))
    desk = one_opening(srv, monkeypatch, url, answer)
    first = asyncio.run(recommend_module.read_again(desk.listings[0], desk.fetch))
    recommend_module._with_posting(desk.listings[0], first)
    assert postings.moved(first)
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [run.job_id]


def test_a_postings_own_apply_is_told_from_anothers():
    def own(link: str, was: dict, url: str = "https://jobs1.example.com/job/JR0049145/engineer") -> bool | None:
        return postings.own_apply(Posting(url=url, seen={"apply": link, "others": False}), was)
    had = {"apply": "https://ats.example.com/apply/777", "others": False}
    assert own("https://ats.example.com/apply/777", had) is True
    # (Phenom's: another each time, the posting's number inside a longer one)
    assert own("https://jobs1.example.com/apply?jobSeqNo=ACMEJR0049145EXTERNAL&pjid=9f2c", had) is True
    assert own("https://ats.example.com/apply/888", had) is False
    assert own("https://h.1.example.com/jobs/999/apply", had, "https://h.1.example.com/jobs/1") is False
    assert own("https://ats.example.com/apply/888", {"api": True}) is None  # (nothing to compare it with)
    assert own("", had) is None  # (a button now, or none at all: the page doesn't say)


OWN = "https://ats.example.com/connect/494282/login"


@pytest.mark.parametrize("links, own", [
    ([OWN], True),
    # (a banner, or a menu's "How to apply", come to stand before it since)
    (["https://careers.example.com/hiring-day/apply", OWN], True),
    (["https://careers.example.com/similar/999/apply", OWN], True),
    # (the same requisition through another service: a saved posting's, Dec 2026)
    (["https://platform.example.net/connect/apply/x?icims_job_id=494282"], True),
    (["https://ats.example.com/connect/999/login"], False),
    (["https://ats.example.com/connect/999/login?client=20264"], False),  # (a client's number, every job's there)
    (["https://ats.example.com/v2/login?id=999"], False),
])
@pytest.mark.parametrize("link", [OWN, "https://ats.example.com/connect/123/login?client=20264",
                                  "https://ats.example.com/v2/login?id=123"])
def test_a_postings_own_apply_is_known_wherever_it_stands(link, links, own):
    links, had = [x.replace(OWN, link) for x in links], link
    if link != OWN:
        links = [x.replace("494282", "123") for x in links]
        own = own and "platform" not in links[0]  # (a short number elsewhere, without the client's, tells nothing)
    page = "<h1>Alpha Wrangler</h1>" + "".join(f'<a href="{x}">Apply</a>' for x in links) + "<p>words</p>"
    posting = postings.parse_html(page, "https://careers.example.com/jobs/35300")
    assert postings.own_apply(posting, {"apply": had, "others": False}) is own
    assert "applies" not in posting.to_dict()


@pytest.mark.parametrize("status", [500, 403])
def test_an_opening_its_systems_api_gave_isnt_stopped_at_when_that_api_fails_once(srv, job_apply_home, monkeypatch,
                                                                                  status):
    url = "https://job-boards.greenhouse.io/acme/jobs/1234567"

    def answer(request: httpx.Request) -> httpx.Response:
        return (httpx.Response(status) if "boards-api" in str(request.url)
                else httpx.Response(200, text=THERE.replace("Alpha Wrangler", "Vacancies")))
    desk = one_opening(srv, monkeypatch, url, answer)
    desk.listings[0]["posting"]["seen"] = {"api": True}
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [run.job_id]


def test_a_closed_posting_sent_to_a_maintenance_job_is_no_site_being_down(srv, job_apply_home, monkeypatch):
    url = "https://careers.example.com/jobs/1"

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/jobs/1":
            return httpx.Response(302, headers={"Location": "/jobs/999/maintenance"})
        return httpx.Response(200, text='<h1>Maintenance</h1><a href="/jobs/999/apply">Apply</a>' + "<p>words</p>" * 60)
    desk = one_opening(srv, monkeypatch, url, answer)
    desk.listings[0]["posting"]["seen"] = {"landed": url, "apply": "", "others": False}
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [] and run.code == "posting_changed"


def test_an_api_that_fails_beside_an_address_now_another_jobs_waits_for_them(srv, job_apply_home, monkeypatch):
    """The address names another job: nothing of the search is needed to see that."""
    url = "https://job-boards.greenhouse.io/acme/jobs/1234567"

    def answer(request: httpx.Request) -> httpx.Response:
        if "boards-api" in str(request.url):
            return httpx.Response(500)
        if "1234567" in request.url.path:
            return httpx.Response(302, headers={"Location": "/acme/jobs/7654321"})
        return httpx.Response(200, text=THERE)
    desk = one_opening(srv, monkeypatch, url, answer)
    desk.listings[0]["posting"]["seen"] = {"api": True}
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [] and run.code == "posting_changed"


@pytest.mark.parametrize("url, down, api", [
    ("https://careers.example.com/jobs/1", "/maintenance", 0),
    ("https://careers.example.com/jobs/1", "", 0),  # (said at the job's own address)
    ("https://acme.wd1.myworkdayjobs.com/Careers/job/Phoenix/Alpha-Wrangler_R123",
     "https://community.workday.com/maintenance-page", 500),
    ("https://acme.wd1.myworkdayjobs.com/Careers/job/Phoenix/Alpha-Wrangler_R123",
     "https://community.workday.com/maintenance-page", 404),  # (its system down: no word that the job is gone)
])
def test_a_site_that_is_down_is_told_by_its_page_whatever_its_menu_has(srv, job_apply_home, monkeypatch, url, down,
                                                                       api):
    """"How to apply" in the menu of "Down for scheduled maintenance", or its API failing too: that isn't another job's
    page. Its own opening says so, and tries again."""
    def answer(request: httpx.Request) -> httpx.Response:
        if "/wday/cxs/" in request.url.path:
            return httpx.Response(api)
        if down and "maintenance" not in request.url.path:
            return httpx.Response(302, headers={"Location": down})
        return httpx.Response(200, text='<title>Down for scheduled maintenance</title><a href="/how">How to apply</a>'
                              "<h1>Down for scheduled maintenance</h1><p>We will be back soon.</p>")
    desk = one_opening(srv, monkeypatch, url, answer)
    if api:
        desk.listings[0]["posting"]["seen"] = {"api": True}
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [run.job_id] and not desk.listings[0].get("changed")


def test_an_api_that_fails_beside_the_employers_own_page_of_the_job_stops_nothing(srv, job_apply_home, monkeypatch):
    """The board sends its visitors to the employer's page, which names no number: the title listed says so."""
    url = "https://job-boards.greenhouse.io/acme/jobs/1234567"

    def answer(request: httpx.Request) -> httpx.Response:
        if "boards-api" in str(request.url):
            return httpx.Response(500)
        if "greenhouse" in str(request.url.host):
            return httpx.Response(302, headers={"Location": "https://acme.example.com/careers/field-service-engineer"})
        return httpx.Response(200, text=THERE)
    desk = one_opening(srv, monkeypatch, url, answer)
    desk.listings[0]["posting"]["seen"] = {"api": True}
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [run.job_id]


@pytest.mark.parametrize("said, told", [
    ("This role has been filled.", True), ("The role is no longer available", True), ("The role was closed!", True),
    ("In this role, you will ensure every work order is closed on time.", False),
    ("The role is responsible for making sure each prescription is filled accurately.", False),
    ("This role is filled with variety.", False), ("The role was filled by a contractor.", False),
    ("The role is closed to external applicants.", False), ("In this role the store is closed at night.", False),
    ("This posting will remain open until the role is filled.", False),
    ("We will email you once the role is closed.", False),
    ("Open until the role is filled. The role is closed.", True),
])
def test_a_role_said_to_be_closed_is_told_from_what_a_role_does(said, told):
    """An open posting's duties were read as its closing, and it was skipped by itself."""
    assert bool(desk_module._role_closed(said)) is told
    assert pipeline._closed_notice({}, said) == ""


def test_a_filled_posting_whose_only_apply_links_are_other_jobs_waits_for_them(srv, job_apply_home, monkeypatch):
    """Its own Apply was a button its script drew, beside "Similar jobs" from the first: the desk pressed theirs."""
    url = "https://careers.example.com/jobs/1"
    similar = '<h2>Similar jobs</h2><a href="/jobs/999/apply">Apply</a>'
    page = "<h1>Field Service Engineer</h1><p>This role has been filled.</p>" + "<p>words</p>" * 60 + similar
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=page))
    desk.listings[0]["posting"]["seen"] = {"landed": url, "apply": "", "others": True}
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [] and run.code == "posting_changed" and "has been filled" in run.reason


def test_a_carry_on_for_one_address_is_never_one_for_another_made_the_same_job(srv, job_apply_home, monkeypatch):
    desk = _idle_desk(srv)
    monkeypatch.setattr(type(srv.tracker()), "merged_into", lambda self, job_id: 2)
    monkeypatch.setattr(type(srv.tracker()), "get",
                        lambda self, job_id, **kw: {"status": "saved"} if job_id == 2 else None)
    one, two = {"id": 1, "state": "queued", "change_ok": True}, {"id": 2, "state": "queued"}
    for entries in ([one, two], [two, one]):
        assert desk.applier._merged_entries(entries) == [{"id": 2, "state": "queued", "submit": False}]


def test_what_the_search_saw_of_a_postings_page_is_kept_with_its_text(job_apply_home):
    """At the job's turn its page is told by what is new on it."""
    url = "https://careers.example.com/jobs/1"
    posting = postings.parse_html(THERE, url)
    assert posting.seen == {"apply": APPLY_1, "others": False}
    recommend_module._Postings(False).put(url, posting, plain=True)
    item: dict = {"url": url}
    recommend_module._with_posting(item, recommend_module._Postings(False).get(url))
    assert item["posting"]["seen"] == posting.seen
    assert postings.parse_html(CLOSED, url).seen == {"apply": "", "others": True}
    # (SuccessFactors' own Apply works only when pressed on its page, so it's no address to open; it is the posting's)
    bound = postings.parse_html(THERE.replace("/jobs/1/apply", "/talentcommunity/apply/1/"), url)
    assert bound.apply_url == "" and bound.seen["apply"].endswith("/talentcommunity/apply/1/")


def test_an_apply_link_under_similar_jobs_is_never_the_postings():
    assert postings.parse_html(CLOSED, "https://careers.example.com/jobs/1").apply_url == ""
    assert postings.parse_html(THERE.replace("</main>", SIMILAR + "</main>"),
                               "https://careers.example.com/jobs/1").apply_url.endswith("/jobs/1/apply")


def test_a_skip_of_the_desks_undone_is_theirs_after_a_restart_too(srv, job_apply_home, monkeypatch):
    url = "https://careers.example.com/jobs/1"
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=CLOSED))
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert run.status == "skipped"

    async def go():
        await desk.applier.unskip(run.job_id)
        desk.applier._queue_owner, desk.applier._closing = True, False
        assert desk.applier._save_queue()
        again = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=CLOSED))  # (listed again)
        again.applier._restore_queue()
        assert (await turn(again, url, opened)).status != "skipped" and opened == [run.job_id]
    asyncio.run(go())


def test_a_carry_on_past_a_changed_posting_is_still_theirs_after_a_restart(srv, job_apply_home, monkeypatch):
    """Pressed, then the desk restarted before the job's turn: the same card asked again."""
    url = "https://careers.example.com/jobs/1"

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=THERE.replace("Field Service Engineer", "Payroll Clerk").replace(
            "Alpha Wrangler", "Payroll Clerk"))
    desk = one_opening(srv, monkeypatch, url, answer)
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert run.need == "posting_changed"

    async def go():
        desk.applier.resume(run.job_id)
        desk.applier._queue_owner, desk.applier._closing = True, False
        assert desk.applier._save_queue()
        again = one_opening(srv, monkeypatch, url, answer)
        again.applier._restore_queue()
        assert again.applier.runs[run.job_id].change_ok
        again.applier._queue_owner, again.applier._closing = True, False
        assert again.applier._save_queue() and '"change_ok": true' in (
            job_apply_home / "desk-queue.json").read_text(encoding="utf-8")  # (a second restart too)
        await turn(again, url, opened)
        assert opened == [run.job_id]
    asyncio.run(go())


@pytest.mark.parametrize("restart", [False, True])
def test_a_posting_that_changed_waits_for_them_after_another_search_and_a_restart(srv, job_apply_home, monkeypatch,
                                                                                  restart):
    """The mark was the listing's alone: a search listed it anew, and the desk went on, and sent it, unasked."""
    employers(job_apply_home, "alpha")
    url = "https://boards.greenhouse.io/alpha/jobs/1"
    serve(monkeypatch, {"alpha": [{**job("alpha", 1), "absolute_url": url}]}, lambda board: asyncio.sleep(0))
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, json={
        "id": 1, "title": "Field Service Engineer", "content": NEW_WORDS, "location": {"name": "Phoenix, AZ"}}))
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert run.need == "posting_changed"

    async def go(desk):
        await desk.find_jobs()
        assert desk.listings and not desk.listings[0].get("changed")
        applier = desk.applier
        if restart:
            applier._queue_owner, applier._closing = True, False  # (its queue kept as it is now)
            assert applier._save_queue()
            kept = (job_apply_home / "desk-queue.json").read_text(encoding="utf-8")
            assert "changed" in kept and "Master" not in kept
            desk = _idle_desk(srv)
            applier = desk.applier
            applier._restore_queue()
        else:
            applier.enqueue(run.job_id, submit=True)
        again = await turn(desk, url, opened)
        assert (again.need, opened) == ("posting_changed", []), again.reason
        applier.resume(run.job_id)
        await turn(desk, url, opened)
        assert opened == [run.job_id]
    asyncio.run(go(desk))


def test_a_job_waits_on_its_postings_reading_only_so_long(srv, job_apply_home, monkeypatch):
    """A site that sent its page a few bytes at a time held the job, and every other in the queue, without end."""
    import job_apply.desk as desk_module

    monkeypatch.setattr(desk_module, "TURN_READ", 0.2, raising=False)
    url = "https://careers.example.com/jobs/1"
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=THERE))

    async def never(u):
        await asyncio.Event().wait()

    desk.fetch = never
    asyncio.run(press_apply(desk, [url]))
    opened: list[int] = []

    async def go():
        await asyncio.wait_for(turn(desk, url, opened), 10)
    asyncio.run(go())
    assert len(opened) == 1 and len(desk.listings) == 1


@pytest.mark.parametrize("page", ["the board", "the posting", "the posting, its title reworded"])
def test_a_greenhouse_posting_its_api_says_is_gone_is_skipped(srv, job_apply_home, monkeypatch, page):
    """Its page then sends to the board's list of jobs, which was read as the posting: opened, its words replaced."""
    url = "https://job-boards.greenhouse.io/alpha/jobs/1"

    def answer(request: httpx.Request) -> httpx.Response:
        if "boards-api" in request.url.host:
            return httpx.Response(404, json={"status": 404})
        if request.url.path.endswith("/jobs/1") and page == "the board":
            return httpx.Response(302, headers={"Location": "https://job-boards.greenhouse.io/alpha?error=true"})
        return httpx.Response(200, text=CAREERS_HOME if page == "the board" else THERE.replace(
            "Service", "Svc" if "reworded" in page else "Service"))

    desk = one_opening(srv, monkeypatch, url, answer)
    desk.listings[0]["posting"]["seen"] = {"api": True}
    asyncio.run(press_apply(desk, [url]))
    opened: list[int] = []
    run = asyncio.run(turn(desk, url, opened))
    if page == "the board":
        assert run.status == "skipped" and "no longer posts it" in run.reason and opened == [] == desk.listings
    elif "reworded" in page:  # (its page is there, with its words and its Apply: never skipped by itself)
        assert run.need == "posting_changed" and "Field Svc Engineer" in run.reason and len(desk.listings) == 1
    else:  # (the API's 404 alone, its page there with its title: not gone)
        assert opened == [run.job_id] and len(desk.listings) == 1


@pytest.mark.parametrize("page", ["<title>Just a moment...</title><p>Checking your browser.</p>", DOWN])
def test_a_greenhouse_address_its_api_never_knew_is_not_gone_for_a_404(srv, job_apply_home, monkeypatch, page):
    """An EU board's: the API this asks answers 404 for every posting there, and its page gave the text."""
    url = "https://job-boards.eu.greenhouse.io/alpha/jobs/1234567"
    desk = one_opening(srv, monkeypatch, url, lambda r: (
        httpx.Response(404) if "boards-api" in r.url.host else httpx.Response(200, text=page)))
    run, opened = at_its_turn(srv, monkeypatch, desk, url)
    assert opened == [run.job_id] and len(desk.listings) == 1


def test_an_opening_first_read_from_a_careers_home_keeps_its_own_address(job_apply_home):
    """The search's own reading of a posting, sent to the careers home, gave another job's Apply as its own."""
    def answer(request: httpx.Request) -> httpx.Response:
        return (httpx.Response(302, headers={"Location": "/careers"}) if request.url.path == "/jobs/1"
                else httpx.Response(200, text=CAREERS_HOME))

    async def fetch(url):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True) as client:
            return await postings.fetch_posting(url, client=client)

    async def search(query, location, limit):
        return {"results": [{"company": "Alpha", "title": "Field Service Engineer", "location": "Phoenix, AZ",
                             "url": "https://careers.example.com/jobs/1", "title_match": True}]}
    out = asyncio.run(recommend(Profile.load(), search, fetch=fetch))
    assert out["results"][0]["posting"]["apply_url"] == "https://careers.example.com/jobs/1"


NEW_WORDS = TEXT + " A Master's degree in electrical engineering is required. Active Top Secret clearance required."


@pytest.mark.parametrize("press", ["carry on", "skip"])
def test_a_posting_that_now_asks_what_the_person_lacks_waits_for_them(srv, job_apply_home, monkeypatch, press):
    """Its words read again at its turn were put in the list and never looked at: it went on, recommended, though it
    asks for a degree now."""
    url = "https://careers.example.com/jobs/1"
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, text=THERE.replace(TEXT, NEW_WORDS))

    desk = one_opening(srv, monkeypatch, url, answer)
    asyncio.run(press_apply(desk, [url]))
    opened: list[int] = []
    run = asyncio.run(turn(desk, url, opened))
    assert (run.status, run.need, run.code, opened) == ("needs_you", "posting_changed", "posting_changed", [])
    assert "This posting has changed since you picked it: " in run.reason and "Master's" in run.reason
    row = desk.listings[0]
    assert not row["fit"]["recommended"] and "Master" in row["posting"]["description"] and len(asked) == 1
    saved = json.loads((job_apply_home / "recommendations.json").read_text(encoding="utf-8"))
    assert saved["results"][0]["changed"]

    async def go():
        if press == "skip":
            await desk.applier.skip(run.job_id)
            return
        # the queue going on by itself, a restart, Submit for me: none of them is the person's yes
        assert (await turn(desk, url, opened)).need == "posting_changed" and opened == []
        desk.applier.resume(run.job_id)
        await turn(desk, url, opened)
    asyncio.run(go())
    assert (run.status, opened) == (("skipped", []) if press == "skip" else (run.status, [run.job_id]))
    assert len(asked) == 1  # (and not read again for it)


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_card_of_a_posting_that_changed_offers_carry_on_and_skip(srv, job_apply_home, monkeypatch):
    url = "https://careers.example.com/jobs/1"
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=THERE.replace(TEXT, NEW_WORDS)))
    asyncio.run(press_apply(desk, [url]))
    run = asyncio.run(turn(desk, url, []))
    pressed: list[int] = []
    monkeypatch.setattr(desk.applier, "resume", lambda job_id: pressed.append(job_id) or run)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk)
                await page.locator("#needs").get_by_role("button", name="Decide").click()
                await page.wait_for_function("() => document.querySelector('#needs').innerText.includes("
                                             "'This posting has changed since you picked it')")
                said = await page.inner_text("#needs")
                assert "Posting changed" in said and "requires a Master's" in said and "Skip" in said
                assert "Show in browser" not in said  # (nothing is open for it yet)
                await page.locator("#needs").get_by_role("button", name="Carry on").first.click()
                await until(lambda: pressed == [run.job_id])
                await browser.close()
        finally:
            await desk.stop()
    asyncio.run(go())


def test_an_opening_that_never_fit_is_not_held_for_words_that_still_dont(srv, job_apply_home, monkeypatch):
    url = "https://careers.example.com/jobs/1"
    desk = one_opening(srv, monkeypatch, url, lambda r: httpx.Response(200, text=THERE.replace(TEXT, NEW_WORDS)))
    desk.listings[0]["posting"]["description"] = NEW_WORDS
    asyncio.run(press_apply(desk, [url]))
    opened: list[int] = []
    run = asyncio.run(turn(desk, url, opened))
    assert opened == [run.job_id]  # (they picked it as it is)


def test_an_opening_shown_by_the_posting_it_had_is_scored_once_not_at_every_merge(srv, job_apply_home, monkeypatch):
    """With a long list and no texts kept (after an update), each second's merge scored them all again: the desk's page
    was held up for a third of the search."""
    import job_apply.desk as desk_module

    names = [f"co{i}" for i in range(5)]
    employers(job_apply_home, *names)
    serve(monkeypatch, {n: [job(n, 10 * i + k) for k in range(3)] for i, n in enumerate(names)},
          lambda board: asyncio.sleep(0.05 * int(board[2:])))
    desk = Desk(srv)
    desk.fetch = reader([])
    asyncio.run(desk.find_jobs())
    assert len(desk.listings) == 15
    scored: list[str] = []
    real = desk_module.with_last_posting

    def counted(prof, row, *a):
        scored.append(row["url"])
        return real(prof, row, *a)

    monkeypatch.setattr(desk_module, "with_last_posting", counted)
    monkeypatch.setattr(desk_module, "SHOW_SECONDS", 0)

    async def held(url):
        await asyncio.Event().wait()

    desk.fetch = held

    desk.search["looked"] = 0  # (the first search's 5 is there until the next one starts)

    async def go():
        desk._search_task = asyncio.create_task(desk.find_jobs())
        await until(lambda: desk.search.get("looked") == 5)
        assert all(r["fit"]["recommended"] for r in desk.listings)
        await desk.stop_search()
    asyncio.run(go())
    assert sorted(scored) == sorted(r["url"] for r in desk.listings)


def _form(title: str) -> str:
    return (f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1><h2>Apply for this job</h2><form>"
            "<label>First name*<input name=fn required></label><label>Last name*<input name=ln required></label>"
            "<label>Email*<input type=email name=em required></label><label>Resume/CV*<input type=file name=resume "
            "required></label><button type=submit>Submit application</button></form></main></body></html>")


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("home", [CAREERS_HOME, CLOSED.replace(NO_LONGER, "We have hired someone.")])
def test_in_the_browser_a_posting_closed_since_the_search_never_fills_another_jobs_form(srv, job_apply_home,
                                                                                        monkeypatch, loop, home):
    """The whole way, with the desk's own reader and browser: the posting's address sends to a careers home listing
    another job, or its page has only another job's Apply. That job's form was opened and filled."""
    asked: list[str] = []

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            page = {"/careers" if home == CAREERS_HOME else "/jobs/1": home,
                    "/jobs/999/apply": _form("Payroll Manager")}.get(self.path, "")
            self.send_response(200 if page else 302)
            if not page:
                self.send_header("Location", "/careers")
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page.encode())))
            self.end_headers()
            self.wfile.write(page.encode())

        def log_message(self, *a):
            pass

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1")
    url = f"http://127.0.0.1:{site.server_port}/jobs/1"
    desk = Desk(srv)
    desk.search.update(status="done", at=time.time(), location="Phoenix, AZ")
    desk.listings = [{"url": url, "title": "Field Service Engineer", "company": "Alpha", "location": "Phoenix, AZ",
                      "posting_kept": True, "read_plain": True, "fit": _fit(80),
                      "posting": {"title": "Field Service Engineer", "description": TEXT}}]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            ids, _ = desk.apply([url], [], submit=False)
            run = desk.applier.runs[ids[0]]
            deadline = time.monotonic() + 60
            while run.status in ("queued", "running") and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert run.status != "ready", run.reason
            assert not any("999" in p for p in asked), asked
        finally:
            await desk.stop()
    try:
        loop.run_until_complete(go())
    finally:
        site.shutdown()
        site.server_close()


# ----------------------------------------------------------------- joined with what 0.4.83 to 0.4.86 changed


def shared_systems(home, monkeypatch, workday: str = "abcdef") -> tuple[set[str], list[str]]:
    """An employer on Greenhouse and several on one Workday data centre, each with one opening. The sites (each host's
    first name) that don't answer, to add to, and those asked."""
    (home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": "Alpha", "search": {"greenhouse": "alpha"}},
        *[{"name": f"Wd {x.upper()}", "search": {"workday": f"https://site{x}.wd1.myworkdayjobs.com/External"}}
          for x in workday]]}), encoding="utf-8")
    down: set[str] = set()
    asked: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        site = request.url.host.split(".")[0]
        asked.append(site)
        await asyncio.sleep(0.01)
        if site in down:
            raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)
        if site == "boards-api":
            return httpx.Response(200, json={"jobs": [job("alpha", 1)]})
        return httpx.Response(200, json={"total": 1, "jobPostings": [
            {"title": "Equipment Technician", "externalPath": f"/job/Phoenix-AZ/T_{site}",
             "locationsText": "Phoenix, AZ"}]})

    monkeypatch.setattr(search_module, "_plain_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(search_module, "RETRY_DELAY", 0)
    return down, asked


def test_openings_are_kept_of_every_employer_of_a_job_system_said_once(srv, job_apply_home, monkeypatch):
    """A job system that isn't answering is one line for all its employers (Reach), those not asked among them: each
    one's openings stay, as of the last search."""
    down, asked = shared_systems(job_apply_home, monkeypatch)
    desk = Desk(srv)
    desk.fetch = reader([])
    asyncio.run(desk.find_jobs())
    everyone = {"Alpha", *(f"Wd {x}" for x in "ABCDEF")}
    assert {r["company"] for r in desk.listings} == everyone and desk.search["errors"] == {}

    down.update(f"site{x}" for x in "abcdef")
    asked.clear()
    asyncio.run(desk.find_jobs())
    assert list(desk.search["errors"]) == ["Workday"] and "job system 6 of" in desk.search["errors"]["Workday"]
    # (24 at once: found out by the four a data centre is asked at once)
    assert len({a for a in asked if a.startswith("site")}) <= 4, asked
    assert {r["company"] for r in desk.listings if r.get("as_of")} == everyone - {"Alpha"}, desk.listings


def test_openings_are_kept_while_the_persons_own_connection_is_down(srv, job_apply_home, monkeypatch):
    down, asked = shared_systems(job_apply_home, monkeypatch, "ab")
    desk = Desk(srv)
    desk.fetch = reader([])
    asyncio.run(desk.find_jobs())
    down.update(["boards-api", "sitea", "siteb"])
    asyncio.run(desk.find_jobs())
    assert list(desk.search["errors"]) == ["Your connection"], desk.search["errors"]
    assert {r["company"] for r in desk.listings if r.get("as_of")} == {"Alpha", "Wd A", "Wd B"}, desk.listings


def test_each_employer_of_a_silent_system_is_told_of_in_plain_words_while_the_search_runs(srv, job_apply_home,
                                                                                         monkeypatch):
    """...one never asked too (it counts as looked at), and so after a Stop, whose errors are those said meanwhile."""
    down, asked = shared_systems(job_apply_home, monkeypatch)
    down.update(f"site{x}" for x in "abcdef")
    said: list[tuple[str, str]] = []
    asyncio.run(_watched(srv, said))
    assert sorted(name for name, _ in said) == ["Alpha", *(f"Wd {x}" for x in "ABCDEF")], said
    silent = "site{}.wd1.myworkdayjobs.com didn't answer. The desk looks again at the next search."
    for x in "abcdef":
        words = dict(said)[f"Wd {x.upper()}"]
        assert words == silent.format(x) if f"site{x}" in asked else words.startswith("The desk didn't ask this"), said
    assert "sitef" not in asked, asked


async def _watched(srv, said: list[tuple[str, str]]) -> None:
    with search_module.watched(search_module.Watch(lambda shared: None, lambda n, rows, e: said.append((n, e)))):
        await srv.search_company_jobs("equipment technician", location="AZ")


def test_a_browser_board_given_up_on_is_read_after_all_once_its_system_answers(srv, job_apply_home, monkeypatch):
    """Boards run beside each other now: two iCIMS portals that don't answer have a third left out while a fourth is
    still being read. Once that one answers, the third is read too."""
    names = ["Dead A", "Slow B", "Dead C", "Later D"]
    (job_apply_home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": "Alpha", "search": {"greenhouse": "alpha"}},
        *[{"name": n, "search": {"icims": n.split()[0].lower() + n[-1].lower()}} for n in names]]}), encoding="utf-8")

    async def wait(board):
        return None

    serve(monkeypatch, {"alpha": [job("alpha", 1)]}, wait)
    opened: list[str] = []

    async def search(fetch, cfg, wording, found, state=None):
        opened.append(cfg)
        await asyncio.sleep(0.05 if cfg.startswith("dead") else 0.8)
        if cfg.startswith("dead"):
            raise RuntimeError(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at https://{cfg}.icims.com/jobs/search")
        found.append(search_module.Listing(cfg, "Equipment Technician", f"https://{cfg}.icims.com/jobs/1/job",
                                           "Phoenix, AZ"))

    monkeypatch.setattr(srv, "icims_search", search)
    out = asyncio.run(srv.search_company_jobs("equipment technician | field service", location="AZ"))
    assert {r["company"] for r in out["results"]} >= {"Slow B", "Later D"}, (opened, out["errors"])
    assert set(out["errors"]) == {"Dead A", "Dead C"}, out["errors"]
    assert opened.count("deada") == opened.count("deadc") == 1, opened


@pytest.mark.parametrize("page", ["loads", "fails another way"])
def test_a_job_systems_third_board_waits_for_one_page_of_the_first_two_not_for_all_of_theirs(srv, job_apply_home,
                                                                                             monkeypatch, page):
    """Only two boards of a system are opened until it's known to be there, and one page says so."""
    names = ["Aa", "Bb", "Cc"]
    (job_apply_home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": n, "search": {"icims": n.lower()}} for n in names]}), encoding="utf-8")
    opened: list[str] = []

    async def search(fetch, cfg, wording, found, state=None):
        opened.append(cfg)
        await asyncio.sleep(0.05)
        if page != "loads":
            raise RuntimeError("the page has no list")

    monkeypatch.setattr(srv, "icims_search", search)
    asyncio.run(srv.search_company_jobs("equipment technician | field service | cook | driver", location="AZ"))
    assert opened[:2] == ["aa", "bb"] and opened.index("cc") <= 4 and len(opened) == 12, opened


@pytest.mark.parametrize("now", ["changed", "the same"])
def test_a_posting_read_again_at_its_turn_shows_on_the_page_at_the_next_poll(srv, job_apply_home, now):
    """The page's rows are kept until the list changes (0.4.83), and this read changed a row in place."""
    desk = _idle_desk(srv)
    url = "https://boards.greenhouse.io/alpha/jobs/1"
    row = {"url": url, "title": "Field Service Engineer", "company": "Alpha", "location": "Phoenix, AZ"}
    first = Posting(url=url, title="Field Service Engineer", location="Phoenix, AZ", description=TEXT * 2)
    desk.listings = [{**recommend_module.with_last_posting(Profile.load(), row, {"posting": first.to_dict()}, "AZ"),
                      "posting_kept": True, "read_plain": True}]

    async def fetch(u):
        more = " A master's degree is required. Must have a master's degree in engineering." if now == "changed" else ""
        return Posting(url=u, title="Field Service Engineer", location="Phoenix, AZ", description=TEXT * 2 + more,
                       salary="$40 an hour", pay_min=40, pay_max=40, pay_period="hour")

    desk.fetch = fetch
    asyncio.run(press_apply(desk, [url]))
    before = desk.state()["listings"][0]
    run = asyncio.run(turn(desk, url, []))
    after = desk.state()["listings"][0]
    assert before["pay"] != after["pay"], (before["pay"], after["pay"])
    assert (run.need == "posting_changed") is (now == "changed") is (before["fit"] != after["fit"])

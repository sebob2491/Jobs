"""The Questions sheet, the page's half: Answer them all in Needs you's header, the sheet's rows (one for a question
two jobs share, one for each of the rest), what's typed surviving a refresh, what Save answers posts, and the toast
for the jobs that carry on. The desk's calls are answered by the test, so what is posted is what is looked at.
Made-up employers only: the repo is public."""

import copy
import json

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk_frame import _canned, _state

from job_apply import similar

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

HEARD = "When can you start?"  # (a question the sheet merges: how they heard is each employer's own)
CHOICES = ["Right away", "In two weeks", "Other"]
EMPLOYERS = {101: "Acme", 102: "Example Fab", 103: "Example Litho", 104: "Example Optics"}


def _questions(job_id: int) -> list[dict]:
    return [{"id": "h", "label": HEARD, "kind": "combobox", "options": CHOICES, "required": True},
            {"id": "e", "label": "Employee ID", "kind": "text", "required": True, "own_id": True},
            {"id": "t", "label": "I agree to the terms", "kind": "checkbox", "required": True}]


def _sheet_state(jobs: int) -> dict:
    """The stops state with only `jobs` jobs waiting on questions (101...), each with the sheet key the desk gives."""
    state = _state("state-stops.json")
    template = next(r for r in state["listings"] if r["job_id"] == 1)
    listings = []
    for n, job_id in enumerate(list(EMPLOYERS)[:jobs]):
        row = copy.deepcopy(template)
        row.update(job_id=job_id, company=EMPLOYERS[job_id], url=f"https://careers.example.com/q/{job_id}")
        qs = _questions(job_id)
        if n == 1:
            qs[1]["given"] = True  # (its Employee ID is answered: left out of the sheet)
        row["run"].update(job_id=job_id, company=EMPLOYERS[job_id], paused_at=1000.0 + n,
                          questions=[{**q, "sheet": similar.sheet_key(q, EMPLOYERS[job_id])} for q in qs])
        listings.append(row)
    state["listings"], state["others"] = listings, []
    return state


async def _sheet(srv, monkeypatch, state, replies=None):
    """(desk, browser, page, posts): the page drawn from `state`, /api/sheet answered with `replies`."""
    desk = _canned(srv, monkeypatch, state)
    posts: list[dict] = []

    async def sheet(route):
        posts.append(json.loads(route.request.post_data or "{}"))
        await route.fulfill(status=200, content_type="application/json", body=json.dumps(
            replies or {"ok": True, "sent": [], "carried": [], "notes": [], "problems": []}))

    await desk.start(port=0, open_browser=False)
    cm = person_browser()
    browser = await cm.__aenter__()
    page = await browser.new_page(viewport={"width": 1280, "height": 1100})
    await page.route("**/api/sheet", sheet)
    await open_desk(page, desk, "home")
    await page.wait_for_selector("#needs .task")
    return desk, cm, page, posts


async def _close(desk, cm):
    await cm.__aexit__(None, None, None)
    await desk.stop()


def test_answer_them_all_shows_with_two_question_jobs_and_the_sheet_says_each_question_once(srv, job_apply_home,
                                                                                         monkeypatch):
    """Test 7."""
    async def go():
        seen = {}
        for jobs in (1, 3):
            desk, cm, page, _ = await _sheet(srv, monkeypatch, _sheet_state(jobs))
            try:
                seen[jobs] = await page.locator('[data-act="sheet-open"]').count()
                if jobs == 3:
                    order = await page.locator("#needs-pass button").all_inner_texts()
                    await page.click('[data-act="sheet-open"]')
                    await page.wait_for_selector("#qsheet[open] .sheet-row")
                    seen["order"] = [t.strip() for t in order]
                    seen["heading"] = await page.inner_text("#qsheet-h")
                    seen["line"] = await page.inner_text("#qsheet-line")
                    rows = await page.locator("#qsheet .sheet-row").all_inner_texts()
                    seen["rows"] = [" ".join(r.split()) for r in rows]
                    buttons = await page.locator("#qsheet .actions button").all_inner_texts()
                    seen["buttons"] = [t.strip() for t in buttons]
            finally:
                await _close(desk, cm)
        return seen

    seen = run(go())
    assert seen[1] == 0 and seen[3] == 1
    assert seen["order"] == ["Answer them all"]  # (Go through them is Start now, in the strip)
    assert seen["heading"] == "Questions"
    assert seen["line"] == "6 questions from 3 jobs. One answer fills every job that asks it. Some are " \
        "asked once for each employer."
    merged = [r for r in seen["rows"] if HEARD in r]
    assert len(merged) == 1 and "Asked by Acme, Example Fab and 1 more" in merged[0]
    assert len([r for r in seen["rows"] if "Employee ID" in r]) == 2
    assert len([r for r in seen["rows"] if "I agree to the terms" in r]) == 3
    assert seen["buttons"] == ["Save answers", "Close"]


def test_what_is_typed_survives_a_refresh_and_save_posts_one_item_for_each_job_of_a_merged_row(srv, job_apply_home,
                                                                                            monkeypatch):
    """Test 8."""
    reply = {"ok": True, "sent": [101], "carried": [102, 103], "notes": [], "problems": []}

    async def go():
        desk, cm, page, posts = await _sheet(srv, monkeypatch, _sheet_state(3), reply)
        try:
            await page.click('[data-act="sheet-open"]')
            await page.wait_for_selector("#qsheet[open] .sheet-row")
            box = page.locator(f'#qsheet input[data-q="{HEARD}"]')
            await box.fill("Other")
            await page.evaluate("() => refresh()")
            await page.wait_for_timeout(300)
            kept = await box.input_value()
            await page.click('[data-act="sheet-save"]')
            await page.wait_for_function("() => document.getElementById('toast').textContent !== ''")
            toast = await page.inner_text("#toast")
            return kept, posts, toast
        finally:
            await _close(desk, cm)

    kept, posts, toast = run(go())
    assert kept == "Other"
    assert len(posts) == 1
    assert sorted(posts[0]["answers"], key=lambda a: a["job_id"]) == [
        {"job_id": j, "label": HEARD, "value": "Other", "remember": True} for j in (101, 102, 103)]  # (no empty rows)
    assert toast == ("Saved. 1 job carries on now. 2 jobs carry on now: every question they asked is answered.")


def test_the_toast_for_the_jobs_a_save_carried_on(srv, job_apply_home, monkeypatch):
    """Test 9."""
    async def go():
        desk, cm, page, _ = await _sheet(srv, monkeypatch, _sheet_state(2))
        try:
            said = {}
            for n in (1, 2):
                said[n] = await page.evaluate("(n) => carriedWords({carried: Array(n).fill(1)})", n)
            said[0] = await page.evaluate("() => carriedWords({carried: []})")
            return said
        finally:
            await _close(desk, cm)

    assert run(go()) == {1: "1 job carries on now: every question it asked is answered.",
                         2: "2 jobs carry on now: every question they asked is answered.", 0: ""}


def test_what_is_typed_stays_when_a_job_above_leaves_the_sheet(srv, job_apply_home, monkeypatch):
    """(the review's 4) Rows are drawn by their own keys: the first row's job leaving the sheet redraws no row below it,
    and the merged row it was in says who asks it now and keeps what was typed."""
    state = _sheet_state(3)
    asks = {101: [0, 1], 102: [0], 103: [1]}  # (Acme: start and its ID; Example Fab: start; Example Litho: its ID)
    for row in state["listings"]:
        qs = _questions(row["job_id"])
        row["run"]["questions"] = [{**qs[n], "sheet": similar.sheet_key(qs[n], row["company"])}
                                   for n in asks[row["job_id"]]]

    async def go():
        desk, cm, page, _ = await _sheet(srv, monkeypatch, state)
        try:
            await page.click('[data-act="sheet-open"]')
            await page.wait_for_selector("#qsheet[open] .sheet-row")
            rows = page.locator("#qsheet .sheet-row")
            before = [" ".join(t.split()) for t in await rows.all_inner_texts()]
            await rows.nth(2).locator("[data-q]").fill("EX-000222")
            await rows.nth(0).locator("[data-q]").fill("In two weeks")
            state["listings"] = [r for r in state["listings"] if r["job_id"] != 101]  # (Acme's job goes on)
            await page.evaluate("() => refresh()")
            await page.wait_for_function("() => document.querySelectorAll('#qsheet .sheet-row').length === 2")
            after = [" ".join(t.split()) for t in await rows.all_inner_texts()]
            values = [await rows.nth(n).locator("[data-q]").input_value() for n in range(2)]
            return before, after, values
        finally:
            await _close(desk, cm)

    before, after, values = run(go())
    assert len(before) == 3 and "Asked by Acme and Example Fab" in before[0] and "Asked by Example Litho" in before[2]
    assert "Asked by Example Fab" in after[0] and "Acme" not in after[0] and "Asked by Example Litho" in after[1]
    assert values == ["In two weeks", "EX-000222"]

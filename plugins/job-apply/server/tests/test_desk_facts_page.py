"""The Common questions card's yes/no facts, the page's half: the About your background group on Your answers, the
Fewer stops tip (Home's alone), what the dialog before Apply says when only the common questions are left, and the
counts. A real desk with a real profile. Made-up people and employers only: the repo is public."""

import json
import time

import pytest
from conftest import browser_available, open_desk, person_browser, press_menu, run
from test_desk import _fit, _preflight_desk

from job_apply import config
from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

FIRST = "background.relatives_at_employer"
LINE = "A No answers every wording of the question. A Yes leaves each one to you, since employers ask for details."


def _desk(srv) -> Desk:
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())
    return desk


def test_the_card_asks_the_unanswered_facts_saves_a_choice_and_keeps_the_answered_ones_below(srv, job_apply_home):
    """Test 6: Your answers shows About your background with a row for each unanswered fact (12, the line under the
    heading as written); choosing No posts /api/profile/fact with that key and answer, and the row moves under Your
    answers, showing the answer, where it can be changed or emptied."""
    desk = _desk(srv)
    posts: list[dict] = []

    async def go():
        await desk.start(port=0, open_browser=False)
        seen: dict = {}
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 900})
                page.on("request", lambda r: posts.append(json.loads(r.post_data))
                        if r.url.endswith("/api/profile/fact") else None)
                await open_desk(page, desk, "answers")
                await page.wait_for_selector("#bank-rest .bankh", state="attached")
                await page.evaluate("document.getElementById('bank-more').open = true")
                seen["heading"] = await page.inner_text("#bank-rest .bankh h3")
                seen["line"] = " ".join((await page.inner_text("#bank-rest [data-note=background]")).split())
                seen["facts"] = await page.eval_on_selector_all("#bank-rest [data-fact]",
                                                                "s => s.map((e) => e.dataset.fact)")
                seen["options"] = await page.eval_on_selector_all(f"[data-fact='{FIRST}'] option",
                                                                  "o => o.map((e) => e.textContent)")
                seen["count"] = await page.inner_text("#bank-count")
                await page.select_option(f"[data-fact='{FIRST}']", "No")
                await page.wait_for_selector(f"#bank-given [data-fact='{FIRST}']", state="attached")
                seen["still_asked"] = await page.locator(f"#bank-rest > .bankq [data-fact='{FIRST}']").count()
                seen["given"] = await page.eval_on_selector(f"#bank-given [data-fact='{FIRST}']", "s => s.value")
                seen["after"] = await page.inner_text("#bank-count")
                seen["facts_after"] = await page.locator("#bank-rest [data-fact]").count()
                await page.click("#bank-done > summary")
                await page.select_option(f"#bank-given [data-fact='{FIRST}']", "")  # (emptied again)
                await page.wait_for_selector(f"#bank-rest [data-fact='{FIRST}']", state="attached")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen["heading"] == "About your background" and seen["line"] == LINE, seen
    assert len(seen["facts"]) == 10 and seen["facts"][0] == FIRST, seen  # (the profile says two already)
    assert seen["options"] == ["", "Yes", "No"], seen
    assert posts == [{"key": FIRST, "answer": "No"}, {"key": FIRST, "answer": ""}], posts
    assert seen["still_asked"] == 0 and seen["given"] == "No" and seen["facts_after"] == 9, seen
    others = len(desk.state()["bank"]) - 6 + 10
    assert seen["count"] == f"6 of the most asked left, {others} others", seen
    assert seen["after"] == f"6 of the most asked left, {others - 1} others", seen
    assert config.Profile.load().get(FIRST) is None  # (emptied)


def test_the_fewer_stops_tip_is_homes_alone_and_leads_to_the_most_asked(srv, job_apply_home):
    """Test 7: the tip about the questions not answered yet shows on Home with Answer them, not on Openings or Your
    answers; its words never send the person to Claude for the background; Answer them lands on Your answers with the
    focus on the most asked question, and the rest unfolded."""
    desk = _desk(srv)
    left = sum(1 for q in [*desk.state()["bank"], *desk.state()["facts"]] if q.get("answer") in (None, ""))

    async def go():
        await desk.start(port=0, open_browser=False)
        seen: dict = {}
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 900})
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#notices .notice.info.tip")
                seen["home"] = " ".join((await page.inner_text("#notices .notice.info.tip")).split())
                seen["asks"] = await page.eval_on_selector_all("#notices [data-act=answer-common]",
                                                               "bs => bs.map((b) => b.innerText)")
                for name in ("openings", "answers"):
                    await press_menu(page, name)
                    seen[name] = await page.locator("#notices .notice.info.tip").count()
                await press_menu(page, "home")
                await page.click("[data-act=answer-common]")
                await page.wait_for_selector("body[data-page=answers]")
                seen["page"] = await page.evaluate("document.body.dataset.page")
                seen["focus"] = await page.evaluate("document.activeElement.dataset.bank || ''")
                seen["open"] = await page.evaluate("document.getElementById('bank-more').open")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen["home"] == f"Fewer stops: {left} common questions are not answered yet. Answer them ✕", seen
    assert seen["asks"] == ["Answer them"] and "ask Claude" not in seen["home"], seen
    assert seen["openings"] == 0 and seen["answers"] == 0, seen
    assert seen["page"] == "answers" and seen["focus"] == desk.state()["bank"][0]["id"] and seen["open"], seen


def test_the_dialog_with_only_the_questions_line_says_answer_them_or_not_now(srv, job_apply_home):
    """Test 8: with only the common questions line, the dialog's buttons read Answer them (the default) and Not now;
    Not now queues the jobs, and a second Apply in the same visit shows no dialog; Answer them goes to the card, with
    the focus on the first fact. With a password line too, the buttons are See to these first and Apply anyway."""
    quiet = _preflight_desk(srv, "https://boards.greenhouse.io/example/jobs/1", "greenhouse")  # (no account, no code)

    async def go():
        await quiet.start(port=0, open_browser=False)
        seen: dict = {"native": []}
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 700})
                page.on("dialog", lambda d: seen["native"].append(d.message))
                await open_desk(page, quiet, "openings")
                await page.wait_for_selector("text=Technician")
                await page.evaluate("selectRecommended()")
                await page.click("#apply")
                await page.wait_for_selector("#preflight[open]")
                seen["lines"] = await page.eval_on_selector_all("#preflight-lines li",
                                                                "ls => ls.map((l) => l.innerText)")
                seen["buttons"] = await page.eval_on_selector_all("#preflight .actions button:not([hidden])",
                                                                  "bs => bs.map((b) => [b.innerText, b.value])")
                seen["focused"] = await page.evaluate("document.activeElement.id")
                await page.keyboard.press("Enter")  # (Answer them)
                await page.wait_for_selector("#preflight", state="hidden")
                await page.wait_for_selector("body[data-page=answers]")
                seen["focus"] = await page.evaluate("document.activeElement.dataset.fact || ''")
                seen["tasks_first"] = list(quiet.applier.tasks)
                await press_menu(page, "openings")
                await page.click("#apply")
                await page.wait_for_selector("#preflight[open]")
                await page.click("#preflight-apply")  # (Not now)
                await page.wait_for_selector("#preflight", state="hidden")
                await _until(lambda: quiet.applier.tasks)
                seen["queued"] = len(quiet.applier.tasks)
                # (said once a visit: the second Apply, for another opening, asks nothing)
                quiet.listings.append({"company": "Example Etch", "title": "Second Tech", "ats": "greenhouse",
                                       "url": "https://boards.greenhouse.io/example/jobs/2", "location": "Phoenix, AZ",
                                       "fit": _fit(80)})
                await page.wait_for_selector("text=Second Tech", timeout=15000)
                await page.evaluate("selectRecommended()")
                await page.click("#apply")
                await page.wait_for_timeout(700)
                seen["second"] = await page.locator("#preflight[open]").count()
                await browser.close()
                return seen
        finally:
            await quiet.stop()

    seen = run(go())
    assert len(seen["lines"]) == 1 and seen["lines"][0].startswith("Answer ") and "common question" in seen["lines"][0]
    assert seen["buttons"] == [["Answer them", "first"], ["Not now", "apply"]], seen
    assert seen["focused"] == "preflight-first" and seen["focus"] == FIRST and seen["tasks_first"] == [], seen
    assert seen["queued"] == 1 and seen["second"] == 0 and seen["native"] == [], seen


def test_the_dialog_with_a_password_line_too_keeps_its_old_words(srv, job_apply_home):
    desk = _preflight_desk(srv, "https://acme.wd1.myworkdayjobs.com/External/job/Phoenix-AZ/Technician_R1", "workday")

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 700})
                await open_desk(page, desk, "openings")
                await page.wait_for_selector("text=Technician")
                await page.evaluate("selectRecommended()")
                await page.click("#apply")
                await page.wait_for_selector("#preflight[open]")
                buttons = await page.eval_on_selector_all("#preflight .actions button:not([hidden])",
                                                          "bs => bs.map((b) => b.innerText)")
                lines = await page.eval_on_selector_all("#preflight-lines li", "ls => ls.map((l) => l.innerText)")
                await page.click("#preflight-apply")  # (Apply anyway: the questions line is now said)
                await page.wait_for_selector("#preflight", state="hidden")
                await _until(lambda: desk.applier.tasks)
                desk.listings.append({"company": "Example Etch", "title": "Second Tech", "ats": "workday",
                                      "url": "https://beta.wd1.myworkdayjobs.com/External/job/Phoenix-AZ/T_R2",
                                      "location": "Phoenix, AZ", "fit": _fit(80)})
                await press_menu(page, "openings")
                await page.wait_for_selector("text=Second Tech", timeout=15000)
                await page.evaluate("selectRecommended()")
                await page.click("#apply")
                await page.wait_for_selector("#preflight[open]")  # (the password line still stops it)
                again = await page.eval_on_selector_all("#preflight-lines li", "ls => ls.map((l) => l.innerText)")
                await browser.close()
                return buttons, lines, again
        finally:
            await desk.stop()

    buttons, lines, again = run(go())
    assert buttons == ["See to these first", "Apply anyway"], buttons
    assert len(lines) == 3 and "common question" in lines[-1], lines  # (the password, the inbox, the questions)
    assert len(again) == 2 and again[0].startswith("Workday: no password saved"), again
    assert "common question" not in again[-1], again


def test_getting_started_and_settings_count_the_facts_with_the_bank(srv, job_apply_home):
    """Test 9: "X of Y answered" is over the bank's questions and the facts, on Getting started's line and Settings'
    row, and the line is done only once both are."""
    desk = _desk(srv)
    for f in desk.state()["facts"][:2]:  # (the tests' profile already says the last two)
        config.save_profile_fact(f["key"], "No")
    total = len(desk.state()["bank"]) + 12  # (after: a No to government work answers the bank's question of it too)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 900})
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#start-lines .item")
                line = await page.evaluate("""() => [...document.querySelectorAll('#start-lines > .item')]
                    .find((l) => l.querySelector('.t').innerText === 'Answer the common questions')
                    .innerText.replace(/\\s+/g, ' ')""")
                await page.goto(f"{desk.url}#settings/profile")
                await page.wait_for_selector("#bank-row-said:not(:empty)")
                row = await page.inner_text("#bank-row-said")
                menu = await page.inner_text("#nav-answers")
                await browser.close()
                return line, row, menu
        finally:
            await desk.stop()

    line, row, menu = run(go())
    assert f"4 of {total} answered. Each answer is one stop fewer." in line and "Answer them" in line, line
    assert row == f"4 of {total} answered." and menu == str(total - 4), (row, menu)


async def _until(test, timeout: float = 10.0) -> None:
    import asyncio

    end = time.time() + timeout
    while not test():
        assert time.time() < end, "never happened"
        await asyncio.sleep(0.05)


def test_each_group_of_facts_has_its_own_line_and_the_employer_list_waits_for_jobs(srv, job_apply_home):
    """The review of A1: the card's one line ("A No answers every wording ...") was wrong for the U.S. service, the
    employer list and agency work. Each group shows under its own line; the employer list's question names the
    employers the profile lists, and with none it says to add them first, with nothing to choose."""
    import yaml

    file = job_apply_home / "profile.yaml"
    data = yaml.safe_load(file.read_text(encoding="utf-8"))
    data["history"] = {}  # (no fact said: every group shows)
    file.write_text(yaml.safe_dump(data), encoding="utf-8")
    listed = config.profile_facts(config.Profile.load())
    desk = _desk(srv)

    async def card(page) -> dict:
        await page.wait_for_selector("#bank-rest .bankh", state="attached")
        await page.evaluate("document.getElementById('bank-more').open = true")
        return {"notes": await page.eval_on_selector_all(
                    "#bank-rest [data-note]", "ns => ns.map((n) => [n.dataset.note, n.innerText.trim()])"),
                "order": await page.eval_on_selector_all(
                    "#bank-rest [data-note], #bank-rest [data-fact], #bank-rest [data-blocked]",
                    "es => es.map((e) => e.dataset.note || e.dataset.fact || 'blocked:' + e.dataset.blocked)"),
                "employers": await page.inner_text(
                    "#bank-rest .bankq:has([data-fact='history.all_employers_listed']) span")}

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 900})
                await open_desk(page, desk, "answers")
                seen = await card(page)
                data["work_history"], data["history"] = [], {"previous_employers": []}
                file.write_text(yaml.safe_dump(data), encoding="utf-8")
                await page.reload()
                await page.wait_for_selector("#bank-rest [data-blocked]", state="attached")
                await page.evaluate("document.getElementById('bank-more').open = true")
                seen["blocked"] = await page.inner_text("#bank-rest [data-blocked]")
                seen["choices"] = await page.locator("#bank-rest [data-fact='history.all_employers_listed']").count()
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen["notes"] == [
        ["background", LINE], ["service", "Your answer is given as it is."],
        ["employers", 'Yes lets the desk answer "No" when an employer isn\'t on your list. No leaves each one to you.'],
        ["agency", 'No lets the desk answer "No" to contract, agency, temp and intern wordings too. Yes leaves each '
                   "one to you."]], seen
    background = [f["key"] for f in listed if f["group"] == "background"]
    assert seen["order"] == ["background", *background, "service", "history.us_military",
                             "history.us_government_employee", "employers", "history.all_employers_listed",
                             "agency", "history.agency_or_contract_work"], seen
    assert seen["employers"] == ("Your profile lists these employers: Intel, Example Fab Services. Is that every "
                                 "employer you have ever worked for, including agencies, temp work, internships and "
                                 "military service?"), seen
    assert seen["blocked"] == "Add your jobs to your profile first, then answer this." and seen["choices"] == 0, seen


@pytest.mark.parametrize("path", ["hourly", "office"])
def test_the_card_shows_the_most_asked_questions_and_folds_the_rest_and_the_background(srv, job_apply_home, path):
    """The card shows the six most asked (for hourly work what its forms ask first); the others, and About your
    background last, wait in the fold."""
    job_apply_home.mkdir(parents=True, exist_ok=True)
    (job_apply_home / "desk.json").write_text(json.dumps({"setup_path": path}), encoding="utf-8")
    desk = _desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 900})
                await open_desk(page, desk, "answers")
                await page.wait_for_selector("#bank-rest .bankh", state="attached")
                await page.evaluate("document.getElementById('bank-more').open = true")
                got = await page.eval_on_selector_all("#bank [data-bank], #bank-rest [data-bank], "
                                                      "#bank-rest [data-fact]",
                                                      "s => s.map((e) => e.dataset.bank || e.dataset.fact)")
                shown = await page.locator("#bank [data-bank]").count()
                await browser.close()
                return got, shown
        finally:
            await desk.stop()

    got, shown = run(go())
    bank = [q["id"] for q in desk.state()["bank"] if q.get("answer") in (None, "")]
    open_facts = [f for f in desk.state()["facts"] if f["answer"] is None]
    groups = list(dict.fromkeys(f["group"] for f in open_facts))  # (the card draws them a group at a time)
    facts = [f["key"] for f in sorted(open_facts, key=lambda f: groups.index(f["group"]))]
    assert got == bank + facts and shown == 6, got
    if path == "hourly":
        assert got[0] == "weekends" and got.index("background.intellectual_property") \
            > got.index("background.board_member"), got

"""The job cards UKG Pro makes from the resume (tests/fixtures/site/ukg-cards.html): a job the person still holds has
the end date the site put on it taken off with the card's own editor, and nothing else is changed
(Applier._end_held_jobs, autofill.held_job_of)."""

import json
import sys
from datetime import date
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml
from conftest import PROFILE, browser_available, fixture_url, run

from job_apply.autofill import held_job_of
from job_apply.config import Profile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from live_audit import page_findings, page_text

DONE = "took the end date off the job you still hold, which the site had read from your resume"
COULDNT = "couldn't take the end date off a job you still hold"
TODAY = date.today()
ENDED = {"title": "Maintenance Technician", "company": "Example Fab Services", "fromMonth": "6", "fromYear": "2018",
         "toMonth": "2", "toYear": "2021"}


def held(**more):
    return {"title": "Equipment Technician, Intel", "company": "Intel", "fromMonth": "3", "fromYear": "2021",
            "toMonth": str(TODAY.month), "toYear": str(TODAY.year), **more}


def job(company="Intel", start="2021-03", end="present", title="Equipment Technician", **more):
    return {"title": title, "company": company, "start": start, "end": end, **more}


@pytest.mark.parametrize("work, card, found, may", [
    ([job()], ("Intel", "March 2021"), True, True),
    ([job(end=None, current=True)], ("Intel", "March 2021"), True, True),
    ([job(end="2022-01")], ("Intel", "March 2021"), False, False),  # (a job that has ended)
    ([job()], ("Intel", "April 2021"), False, False),  # (not that job's start)
    ([job(start="2021")], ("Intel", "March 2021"), False, False),  # (the profile's start gives no month)
    ([job()], ("Intel", ""), False, False),  # (a card with no start isn't touched)
    ([job()], ("", "March 2021"), False, False),
    ([job()], ("Example Plant", "March 2021"), False, False),  # (not one of the profile's employers)
    ([job(), job(start="2018-01", end="2020-12")], ("Intel", "March 2021"), True, True),  # (two jobs at one employer)
    ([job(), job(start="2018-01", end="2020-12")], ("Intel", "January 2018"), False, False),
    ([job(), job(start="2019-01")], ("Intel", "March 2021"), False, True),  # (two still held: not certain)
    ([job(), job(end="2021-09")], ("Intel", "March 2021"), False, True),  # (both began then: not certain)
])
def test_a_saved_card_is_the_held_job_only_where_that_is_certain(work, card, found, may):
    entry, maybe = held_job_of(Profile({"work_history": work}), *card)
    assert (entry is not None, maybe) == (found, may), entry


browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


def walk(srv, job_apply_home, query="", cards=None, work=None, change=None, submit=False):
    """A job applied to on the cards page: the run, what its page had pressed, its cards as saved, and its text."""
    from test_pipeline import state, until

    from job_apply.desk import Desk

    if work is not None:
        profile = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
        (job_apply_home / "profile.yaml").write_text(yaml.safe_dump({**profile, "work_history": work}),
                                                     encoding="utf-8")
    if cards is not None:
        query += ("&" if query else "?") + "cards=" + quote(json.dumps(cards))
    added = srv.add_job(url=fixture_url("site/ukg-cards.html") + query, title="Field Service Technician",
                        company="Example Fab")["job"]
    desk = Desk(srv)
    applier = desk.applier
    applier.auto_submit = submit  # ("Submit for me", as the desk's page sets it)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(added["id"], submit=submit)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            if change is not None:
                await change(desk, applier, r)
                await until(lambda: r.status not in ("queued", "running"), about=state(r))
            seen = await r.page.evaluate("() => ({pressed: window.pressed, records: window.records})")
            return r, seen["pressed"], seen["records"], page_text(await r.page.content())
        finally:
            await applier.stop()

    return run(go())


@browser
@pytest.mark.parametrize("work", [None, [{**PROFILE["work_history"][0], "end": None, "current": True},
                                         PROFILE["work_history"][1]]], ids=["end-present", "current-no-end"])
def test_the_end_date_the_site_read_is_taken_off_the_job_still_held_before_the_review_page(srv, job_apply_home, work):
    """UKG Pro (Nikon, UCT, Desert Financial, run 8537): "March 2021 - December 2026" on a job still held. The card's
    own editor takes it off and puts the profile's title in; the job that ended keeps its end."""
    r, pressed, records, text = walk(srv, job_apply_home, work=work)
    assert (r.status, r.need) == ("ready", ""), (r.status, r.reason, r.log)
    assert (records[0]["toMonth"], records[0]["toYear"], records[0]["title"]) == ("", "", "Equipment Technician"), r.log
    assert records[0]["company"] == "Intel" and records[0]["fromYear"] == "2021", records[0]
    assert records[1] == ENDED, records[1]
    assert pressed == ["edit Intel", "save"], pressed
    assert r.log.count(DONE) == 1, r.log
    assert "end date" not in r.reason, r.reason
    profile = {"work": work or PROFILE["work_history"], "education": PROFILE["education_history"]}
    assert list(page_findings("ukg", text, profile)) == []


@browser
@pytest.mark.parametrize("query, ended", [("?bare", True), ("?bare&refuse", False)])
def test_the_editors_own_save_and_cancel_are_found_by_their_words_where_they_arent_named(srv, job_apply_home, query,
                                                                                         ended):
    """No saved page holds the work editor's Save and Cancel (UKG draws them as it opens): where they carry no
    data-automation, the card's buttons that say Save and Cancel are pressed."""
    r, pressed, records, _ = walk(srv, job_apply_home, query)
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert (records[0]["toYear"] == "") is ended, (pressed, records[0], r.log)
    assert pressed == ["edit Intel", "save"] + ([] if ended else ["cancel"]), pressed


@browser
def test_submit_for_me_sends_once_the_end_date_is_off(srv, job_apply_home):
    """(The control for the holds below: with the card put right, "Submit for me" presses Submit.)"""
    r, pressed, records, _ = walk(srv, job_apply_home, submit=True)
    assert records[0]["toYear"] == "" and pressed == ["edit Intel", "save", "submit"], (pressed, r.log)


@browser
@pytest.mark.parametrize("query", ["?noeditor", "?refuse", "?keeps"])
def test_a_card_the_desk_cant_end_is_left_as_it_was_and_said_so_and_never_sent_by_itself(srv, job_apply_home, query):
    r, pressed, records, _ = walk(srv, job_apply_home, query, submit=True)
    assert (r.status, r.need) == ("ready", ""), (r.status, r.reason, r.log)
    assert (records[0]["toYear"], records[0]["title"]) == (str(TODAY.year), "Equipment Technician, Intel"), records[0]
    assert "submit" not in pressed, pressed
    assert pressed.count("edit Intel") == 1, pressed  # (once a card a job)
    assert ("cancel" in pressed) == (query != "?noeditor" and query != "?keeps"), pressed
    assert any(line.startswith(COULDNT) for line in r.log) and DONE not in r.log, r.log
    assert "a job you still hold may show an end date" in r.reason, r.reason
    assert r.look_at and r.reason.count("Submit for me left it for you") == 1, (r.reason, r.look_at)
    assert not any(value in line for line in r.log if "end date" in line
                   for value in (str(TODAY.year), "Intel")), r.log


@browser
def test_an_end_date_still_shown_holds_it_where_the_look_over_it_has_nothing_to_say(srv, job_apply_home, monkeypatch):
    """The desk's look over an application reads the review page's words, which may not show the job's dates: the card
    that still shows an end holds it by itself, and the card says so, once."""
    from job_apply.pipeline import Applier

    async def nothing(self, run, data):
        return []

    monkeypatch.setattr(Applier, "_to_look_at", nothing)
    r, pressed, _, _ = walk(srv, job_apply_home, "?refuse", submit=True)
    assert (r.status, r.need, r.look_at) == ("ready", "", []), (r.status, r.reason, r.log)
    assert "submit" not in pressed, pressed
    assert "a job you still hold may show an end date" in r.reason, r.reason
    assert r.reason.count("Submit for me left it for you") == 1, r.reason


@browser
@pytest.mark.parametrize("cards, work", [
    ([ENDED], None),
    ([held(fromMonth="4")], None),
    ([held(fromMonth="", fromYear="")], None),
    ([held()], [job(), job(start="2019-01")]),
], ids=["ended", "another-start", "no-start", "two-held"])
def test_a_card_that_isnt_certainly_the_held_job_is_not_opened(srv, job_apply_home, cards, work):
    r, pressed, records, _ = walk(srv, job_apply_home, cards=cards, work=work)
    assert (r.status, pressed, records) == ("ready", [], cards), (r.status, r.reason, r.log)
    assert not any("end date" in line for line in r.log), r.log


@browser
def test_of_two_jobs_at_one_employer_only_the_one_still_held_is_ended(srv, job_apply_home):
    earlier = {"title": "Trainee", "company": "Intel", "fromMonth": "1", "fromYear": "2018", "toMonth": "12",
               "toYear": "2020"}
    work = [job(), job(start="2018-01", end="2020-12", title="Trainee")]
    r, pressed, records, _ = walk(srv, job_apply_home, cards=[earlier, held()], work=work)
    assert records[0] == earlier and records[1]["toYear"] == "", records
    assert pressed == ["edit Intel", "save"] and r.log.count(DONE) == 1, (pressed, r.log)


@browser
def test_a_card_the_person_changed_by_hand_is_left_as_they_made_it(srv, job_apply_home):
    """The desk ends the card, then stops for a question. The person puts an end date back on it themselves and
    carries on: it stays theirs, and Submit for me doesn't send the application."""
    async def change(desk, applier, r):
        assert r.need == "questions", (r.need, r.reason)
        await r.page.evaluate("() => { window.records[0].toYear = '2025'; window.records[0].toMonth = '5';"
                              " document.querySelector('[data-automation=date-range-label]').textContent ="
                              " 'March 2021 - May 2025'; }")
        desk.answer(r.job_id, [{"label": q["label"], "value": "Yes", "remember": False} for q in r.questions])

    r, pressed, records, _ = walk(srv, job_apply_home, "?question", change=change, submit=True)
    assert (r.status, r.need) == ("ready", ""), (r.status, r.reason, r.log)
    assert (records[0]["toYear"], pressed) == ("2025", ["edit Intel", "save"]), (records[0], pressed)
    assert "so Submit for me left it for you" in r.reason, r.reason


@browser
def test_an_end_that_isnt_this_month_is_never_touched(srv, job_apply_home):
    """The site's reading puts the day's month there: any other end is one the person, or an earlier visit, gave."""
    cards = [held(toMonth="5", toYear="2025"), ENDED]
    r, pressed, records, _ = walk(srv, job_apply_home, cards=cards, submit=True)
    assert (r.status, pressed, records) == ("ready", [], cards), (r.status, pressed, r.log)
    assert "so Submit for me left it for you" in r.reason, r.reason


@browser
@pytest.mark.parametrize("how", ["draft", "editor-open"])
def test_nothing_is_touched_on_a_saved_draft_or_while_an_editor_is_open(srv, job_apply_home, how):
    async def change(desk, applier, r):
        r.cards_ended.clear()
        r.draft = how == "draft"
        await r.page.evaluate("([today, how]) => { window.pressed.length = 0;"
                              " Object.assign(window.records[0], {toMonth: today[0], toYear: today[1]});"
                              " const li = document.querySelector('li');"
                              " li.querySelector('[data-automation=date-range-label]').textContent ="
                              " 'March 2021 - ' + today[2];"
                              " if (how === 'editor-open') document.querySelectorAll('li')[1]"
                              ".querySelector('.dialogBox').classList.add('in'); }",
                              [[str(TODAY.month), str(TODAY.year), TODAY.strftime("%B %Y")], how])
        applier.resume(r.job_id)

    r, pressed, records, _ = walk(srv, job_apply_home, "?question", change=change)
    assert (pressed, records[0]["toYear"]) == ([], str(TODAY.year)), (pressed, r.log)


@browser
def test_a_card_the_person_saved_before_the_desk_ever_saw_it_is_left_as_they_left_it(srv, job_apply_home):
    """The desk stopped on a first step; in its window the person answered, went on to the cards and saved one of their
    own making, then pressed Carry on. The desk removed their end date and put the profile's title over theirs (the
    review of the stops package): a card on the page at a Carry on is theirs."""
    mine = {"title": "Senior Equipment Technician", "toMonth": "12", "toYear": str(TODAY.year)}

    async def change(desk, applier, r):
        await r.page.select_option("#ot", "Yes")
        await r.page.get_by_role("button", name="Save and continue").click()
        card = r.page.locator('li[data-automation="panel-list-item"]').first
        await card.locator('[data-automation="edit-button"]').click()
        await card.locator('[data-automation="job-title-textbox"]').fill(mine["title"])
        await card.locator('[data-automation="to-month-dropdown"]').select_option(mine["toMonth"])
        await card.locator('[data-automation="to-year-textbox"]').fill(mine["toYear"])
        await card.locator('[data-automation="save-button"]').click()
        await card.locator('[data-automation="work-experience-item"]').wait_for(state="hidden")
        applier.resume(r.job_id)

    r, pressed, records, _ = walk(srv, job_apply_home, "?walk", change=change, submit=True)
    assert {k: records[0][k] for k in mine} == mine, (records[0], r.log)
    assert pressed == ["edit Intel", "save"], pressed  # (the person's own two presses, and no Submit)
    assert DONE not in r.log, r.log
    assert "a job you still hold may show an end date" in r.reason, r.reason


async def saves_a_card_and_goes_back(r, back=True, edits=True):
    """On the walk's first step, in the desk's browser: the person answers its question themselves, goes on to the cards
    and ends the job they hold this month, then goes back to the first step (the site's own way back)."""
    from test_pipeline import listening

    await listening(r)
    await r.page.click("#ot")
    await r.page.select_option("#ot", "Yes")
    if not edits:
        return
    first = await r.page.evaluate_handle("() => [document.getElementById('extra').innerHTML,"
                                         " document.querySelector('form > button')]")
    await r.page.get_by_role("button", name="Save and continue").click()
    card = r.page.locator('li[data-automation="panel-list-item"]').first
    await card.locator('[data-automation="edit-button"]').click()
    await card.locator('[data-automation="to-month-dropdown"]').select_option(str(TODAY.month))
    await card.locator('[data-automation="to-year-textbox"]').fill(str(TODAY.year))
    await card.locator('[data-automation="save-button"]').click()
    await card.locator('[data-automation="work-experience-item"]').wait_for(state="hidden")
    if back:
        await first.evaluate("([html, next]) => { document.getElementById('second').hidden = true;"
                             " document.getElementById('extra').innerHTML = html;"
                             " document.getElementById('ot').value = 'Yes';"
                             " document.getElementById('apply').appendChild(next); }")


@browser
@pytest.mark.parametrize("how", ["carry-on", "straight-on", "practice"])
def test_an_end_date_the_person_put_on_a_card_and_came_back_from_is_theirs(srv, job_apply_home, how):
    """They went on to the cards by hand, ended the job they hold this month themselves, and went back a step before
    Carry on: the desk found the cards a step later, took their end for the site's reading and took it off, and called
    the application ready with nothing said (the package's last check)."""
    if how == "practice":
        profile = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
        profile["settings"] = {**(profile.get("settings") or {}), "submit_mode": "dry_run"}
        (job_apply_home / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")

    async def change(desk, applier, r):
        if how == "practice":
            from test_pipeline import until
            await until(lambda: srv.browser.marked(r.page))
            r.left_page = {}  # (nothing of the page is kept there: only that the tab is listened to)
        await saves_a_card_and_goes_back(r)
        if how == "carry-on":  # (as the desk's Carry on: what they typed heard, a fix offered, and the pass)
            await applier.hear(r.job_id)
            await applier.corrections(r.job_id)
        applier.resume(r.job_id)

    r, pressed, records, _ = walk(srv, job_apply_home, "?walk", change=change, submit=True)
    assert (records[0]["toMonth"], records[0]["toYear"]) == (str(TODAY.month), str(TODAY.year)), (pressed, r.log)
    assert pressed == ["edit Intel", "save"], pressed  # (their own two presses, and no Submit)
    assert r.status == "ready" and "a job you still hold may show an end date" in r.reason, (r.status, r.reason)
    assert any(line.startswith("left the end date on a job you still hold") for line in r.log), r.log


@browser
@pytest.mark.parametrize("how", ["on the card", "in the window"])
def test_a_question_answered_before_the_cards_leaves_them_to_the_desk(srv, job_apply_home, how):
    """The nearest that must not change: the person answered the first step on the desk's card, or typed the answer in
    the desk's browser, and never went on to the cards. The end date there is the site's, and comes off."""
    async def change(desk, applier, r):
        if how == "on the card":
            desk.answer(r.job_id, [{"label": q["label"], "value": "Yes", "remember": False} for q in r.questions])
            return
        await saves_a_card_and_goes_back(r, edits=False)
        await applier.hear(r.job_id)
        await applier.corrections(r.job_id)
        applier.resume(r.job_id)

    r, pressed, records, _ = walk(srv, job_apply_home, "?walk", change=change, submit=True)
    assert (records[0]["toYear"], pressed) == ("", ["edit Intel", "save", "submit"]), (records[0], r.log)


@browser
def test_a_card_in_an_application_begun_before_the_desk_started_is_left_as_it_is(srv, job_apply_home, monkeypatch):
    """What the person did there before the desk was started isn't known, and the site may show no sign of a draft."""
    from job_apply import pipeline

    monkeypatch.setattr(pipeline, "begun_before", lambda srv, run: True)
    r, pressed, records, _ = walk(srv, job_apply_home, submit=True)
    assert (records[0]["toYear"], pressed) == (str(TODAY.year), []), (pressed, r.log)
    assert r.status == "ready" and "a job you still hold may show an end date" in r.reason, (r.status, r.reason)


@browser
def test_a_title_that_isnt_the_sites_own_reading_is_never_replaced(srv, job_apply_home):
    r, pressed, records, _ = walk(srv, job_apply_home, cards=[held(title="Senior Equipment Technician"), ENDED])
    assert (records[0]["title"], records[0]["toYear"]) == ("Senior Equipment Technician", ""), (records[0], r.log)
    assert pressed == ["edit Intel", "save"], pressed


@browser
def test_a_list_drawn_again_after_a_save_never_has_another_job_edited(srv, job_apply_home):
    """With two held jobs, a site that moved the saved card to the end of its list had the desk edit the next one by
    its old place: a job the person left lost its end date and took the other job's title (the review)."""
    diner = {"title": "Cook, Example Diner", "company": "Example Diner", "fromMonth": "5", "fromYear": "2022",
             "toMonth": str(TODAY.month), "toYear": str(TODAY.year)}
    fab = dict(ENDED)
    work = [job(), job("Example Diner", "2022-05", title="Cook"),
            job("Example Fab Services", "2018-06", "2021-02", "Maintenance Technician")]
    r, pressed, records, _ = walk(srv, job_apply_home, "?reorder", cards=[held(), diner, fab], work=work)
    saved = {c["company"]: (c["title"], c["toYear"]) for c in records}
    assert saved == {"Intel": ("Equipment Technician", ""), "Example Diner": ("Cook", ""),
                     "Example Fab Services": ("Maintenance Technician", "2021")}, (saved, r.log)
    assert pressed == ["edit Intel", "save", "edit Example Diner", "save"], pressed
    assert r.status == "ready" and "end date" not in r.reason, (r.status, r.reason, r.log)


@browser
def test_a_card_that_isnt_the_one_judged_is_never_opened(srv, job_apply_home):
    """(end_job_card itself: the card at that place is read again before its pencil.)"""
    async def go():
        await srv.browser.goto(fixture_url("site/ukg-cards.html"))
        cards = await srv.browser.job_cards()
        ended = await srv.browser.end_job_card({**cards[0], "at": 1}, "")
        return ended, await (await srv.browser.page()).evaluate("() => window.pressed")

    ended, pressed = run(go())
    assert (ended, pressed) == (False, [])

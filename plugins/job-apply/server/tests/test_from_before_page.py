"""The page's half of a way on without a resume, and of no question asked twice: Apply's window, a stopped card's and
Settings' two buttons, and the line that folds the questions answered from before away. Made-up people and employers
only: the repo is public."""

import json

import pytest
from conftest import browser_available, open_desk, person_browser
from conftest import run as run_async
from test_desk_sheet import _ask, _stopped
from test_from_before import START, WEEKENDS, WELD, YES_NO, _wants_resume, no_resume  # noqa: F401  (a fixture)
from test_simple_resume import JOB

from job_apply import config
from job_apply.desk import Desk
from job_apply.pipeline import question_key

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

MINE = {"name": "mine.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4\n% mine\n"}


@pytest.fixture
def desk(srv, monkeypatch):
    async def pdf(page):
        return b"%PDF-1.4\n% made\n"
    monkeypatch.setattr("job_apply.render.print_pdf", pdf)
    d = Desk(srv)
    d.applier.start = lambda: None
    return d


def _with_a_job(*jobs):
    path = config.profile_path()
    for key, value in (("work_history", list(jobs)), ("education_history", [])):
        path.write_text(config.set_yaml_value(path.read_text(encoding="utf-8"), (key,), value), encoding="utf-8")


def _page(desk, body, at="home"):
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 1000})
                page.set_default_timeout(8000)
                await open_desk(page, desk, at)
                return await body(page)
        finally:
            await desk.stop()
    return run_async(go())


async def _seen(page, selector):
    return [t for el in await page.query_selector_all(selector) if await el.is_visible()
            for t in [(await el.inner_text()).strip()]]


async def _press_apply(page, url):
    await page.evaluate("(url) => { selected.add(url); renderRows(); }", url)
    await page.click("#apply")
    await page.wait_for_selector("#preflight[open]")


async def _pick(page, selector):
    async with page.expect_file_chooser() as chooser:
        await page.click(selector)
    await (await chooser.value).set_files(MINE)


def _opening(srv):
    return srv.add_job(url="https://example.com/a", title="FSE", company="Example Fab")["job"]


@pytest.fixture
def answered(monkeypatch):
    """Every common question answered, so that Apply has nothing else to say."""
    monkeypatch.setattr(Desk, "questions_left", lambda self: 0)


@pytest.mark.parametrize("way", ["without", "a file", "make", "make, with no job", "make, given up"])
def test_apply_with_no_resume_asks_once_and_the_same_press_goes_on(srv, desk, no_resume, answered, way):  # noqa: F811
    job = _opening(srv)
    _with_a_job(*([] if way == "make, with no job" else [JOB]))

    async def body(page):
        await _press_apply(page, job["url"])
        said = await _seen(page, "#preflight li, #preflight button")
        assert said == ["You have no resume. Many forms ask for one.", "Make a simple one", "Choose a file",
                        "Apply without"]
        if way == "without":
            await page.click("#preflight-apply")
        elif way == "a file":
            await _pick(page, "#preflight-pick")
        else:
            await page.click("#preflight-make")
            if way == "make, with no job":
                await page.wait_for_selector("[data-step='6']:not([hidden]) [data-act=setup-add-job]")
                await page.click("[data-act=setup-add-job]")
                for key, value in (("title", "Cashier"), ("company", "Example Market"), ("start", "2022-05"),
                                   ("end", "present")):
                    await page.fill(f"[data-sf-row=jobs][data-k={key}]", value)
                await page.click("[data-act=setup-make]")
            await page.wait_for_selector("#setup-make iframe")
            assert not config.Profile.load().document_files("resume") and not desk.applier.runs  # (shown first)
            if way == "make, given up":
                await page.click("[data-act=setup-close]")
                await page.wait_for_function("document.querySelector('#toast').innerText.includes('Press Apply again')")
                return
            await page.click("[data-act=setup-make-keep]")
        await page.wait_for_function("!document.querySelector('dialog[open]') && !selected.size && !applying")
    _page(desk, body, "openings")
    assert list(desk.applier.runs) == ([] if way == "make, given up" else [job["id"]])
    assert bool(config.Profile.load().document_files("resume")) == (way not in ("without", "make, given up"))


def test_the_questions_are_asked_beside_the_resume_and_never_in_a_second_window(srv, desk, no_resume):  # noqa: F811
    """What was picked beside "You have no resume" is kept once there is one, before the job is queued."""
    job = _opening(srv)

    async def body(page):
        await _press_apply(page, job["url"])
        lines, buttons = await _seen(page, "#preflight li"), await _seen(page, "#preflight .actions button")
        asked = await page.evaluate("[...document.querySelectorAll('#preflight-questions input')]"
                                    ".map((e) => e.dataset.ask)")
        await page.check(f"#preflight-questions [data-ask={asked[-1]}][value=No]")
        await page.evaluate("""() => { window.opened = 0; new MutationObserver(() => {
            if (document.querySelector('#preflight').open) window.opened += 1;
        }).observe(document.querySelector('#preflight'), {attributes: true, attributeFilter: ['open']}); }""")
        await _pick(page, "#preflight-pick")
        await page.wait_for_function("!document.querySelector('dialog[open]') && !selected.size && !applying")
        return lines, buttons, asked[-1], await page.evaluate("window.opened")
    lines, buttons, picked, opened = _page(desk, body, "openings")
    assert len(lines) == 1 and lines[0].startswith("You have no resume"), lines
    assert buttons == ["Make a simple one", "Choose a file", "Apply without"] and opened == 0, buttons
    assert list(desk.applier.runs) == [job["id"]] and config.Profile.load().document_files("resume")
    assert {a["bank"]: a["answer"] for a in config.saved_answers() if a.get("bank")} == {picked: "No"}


@pytest.mark.parametrize("way", ["a file", "make"])
def test_a_card_stopped_for_the_resume_has_the_two_ways_and_every_such_job_carries_on(srv, desk, no_resume,  # noqa: F811
                                                                                     way):
    _with_a_job(JOB)
    first, second = _wants_resume(srv, desk), _wants_resume(srv, desk, "Example Litho")
    other = _wants_resume(srv, desk, "Example Optics", asks=[_ask(WELD)])

    async def body(page):
        card = f'.task[data-task="{first.job_id}"]'
        await page.wait_for_selector(card)
        row = await _seen(page, f"{card} .trow .acts .btn")
        main = await _seen(page, f"{card} .tbody .actions button")
        also = await _seen(page, f'.task[data-task="{other.job_id}"] .tbody .actions button')
        if way == "a file":
            await _pick(page, f"{card} [data-job-act=pick_resume]")
        else:
            await page.click(f"{card} .trow [data-job-act=make_resume]")
            await page.click("[data-act=setup-make-keep]")
        await page.wait_for_function("document.querySelector('#toast').innerText.includes('2 jobs')")
        said = await page.inner_text("#toast")
        await page.wait_for_function("!document.querySelector('[data-job-act=pick_resume]')")
        return row, main, also, said, await page.inner_text(f'.task[data-task="{other.job_id}"]')
    row, main, also, said, left = _page(desk, body)
    assert row[0] == "Make a simple one" and main == ["Choose a file", "More"], main
    assert also == ["Choose a file", "Save and carry on", "More"]
    assert said == "That is your resume now. 2 jobs that waited for it carry on."
    assert first.status == second.status == "queued" and other.status == "needs_you"
    assert "You have a resume now" in left and "doesn't have one" not in left


def test_settings_offers_to_make_one_only_while_there_is_none(srv, desk, no_resume):  # noqa: F811
    _with_a_job(JOB)

    async def body(page):
        before = await _seen(page, "#set-resume-make, #set-resume")
        await page.click("#set-resume-make")
        await page.click("[data-act=setup-make-keep]")
        await page.wait_for_function("document.querySelector('#set-resume-make').hidden")
        return before, await page.inner_text("#set-resume-said")
    before, now = _page(desk, body, "settings/documents")
    assert before == ["Make a simple one", "Choose a file"] and now.endswith(".pdf")


CARD = "#needs .task"
ASKED = f"{CARD} [data-body] [data-q]"


def test_what_is_answered_from_before_is_one_line_and_carry_on_sends_only_the_rest(srv, desk):
    config.save_answer(START, "The first of May")
    config.save_answer(WEEKENDS, "Yes")
    job_id = _stopped(srv, desk, "Example Fab", [_ask(START), _ask(WEEKENDS, YES_NO), _ask(WELD)])

    async def body(page):
        line = f"{CARD} details.before"
        await page.wait_for_selector(line)
        out = {"line": await _seen(page, f"{line} summary"),
               "asked": [await el.get_attribute("data-q") for el in await page.query_selector_all(ASKED)
                         if await el.is_visible()],
               "turns": await page.evaluate("turnsSaid(turns())")}
        await page.click(f"{line} summary")
        await page.wait_for_selector(f"{line} li")
        out["seen"] = await _seen(page, f"{line} li")
        await page.click(f"{line} li:has-text('weekends') button")
        out["focus"] = await page.evaluate("document.activeElement.dataset.q")
        out["then"] = await _seen(page, f"{line} summary")
        sent = []
        page.on("request", lambda r: sent.append(json.loads(r.post_data)) if r.url.endswith("/api/answer") else None)
        await page.fill(f'{CARD} input[data-q="{WELD}"]', "3")
        await page.click(f"{CARD} [data-job-act=save]")
        await page.wait_for_function("!document.querySelector('#needs [data-job-act=save]')")
        return out, sent
    out, [sent] = _page(desk, body)
    assert out["line"] == ["2 more are answered from before. See them"] and out["asked"] == [WELD]
    assert "1 question" in out["turns"], out["turns"]
    assert [s.split("\n")[0] for s in out["seen"]] == [f"{START}: The first of May Change", f"{WEEKENDS}: Yes Change"]
    assert out["focus"] == WEEKENDS and out["then"] == ["1 more is answered from before. See it"]
    assert [a["label"] for a in sent["answers"]] == [WELD]
    assert desk.applier.runs[job_id].status == "queued"


def test_a_change_to_one_goes_in_this_application(srv, desk):
    config.save_bank_answer("weekends", "Yes")
    job_id = _stopped(srv, desk, "Example Fab", [_ask(WEEKENDS, YES_NO), _ask(WELD)])

    async def body(page):
        await page.click(f"{CARD} details.before summary")
        await page.click(f"{CARD} details.before li button")
        await page.fill(f'{CARD} [data-q="{WEEKENDS}"]', "No")
        await page.click(f"{CARD} [data-job-act=save]")
        await page.wait_for_function("!document.querySelector('#needs [data-job-act=save]')")
    _page(desk, body)
    assert desk.applier.runs[job_id].once[question_key(WEEKENDS)] == "No"


def test_a_change_left_empty_says_what_goes_in(srv, desk):
    config.save_answer(START, "The first of May")
    _stopped(srv, desk, "Example Fab", [_ask(START), _ask(WELD)])

    async def body(page):
        await page.click(f"{CARD} details.before summary")
        await page.click(f"{CARD} details.before li button")
        await page.evaluate("refresh()")
        said = await _seen(page, f"{CARD} .kept")
        ids = (await page.get_attribute(f'{CARD} input[data-q="{START}"]', "aria-describedby")).split()
        return said, await page.evaluate("(id) => document.getElementById(id).innerText", ids[-1])
    said = "Left empty, \u201cThe first of May\u201d goes in as before."
    assert _page(desk, body) == ([said], said)


def test_a_paused_queue_is_said_where_a_resume_lets_a_job_go_on(srv, desk, no_resume):  # noqa: F811
    _with_a_job(JOB)
    run = _wants_resume(srv, desk)
    desk.applier.paused = True

    async def body(page):
        await _pick(page, f'.task[data-task="{run.job_id}"] [data-job-act=pick_resume]')
        await page.wait_for_function("document.querySelector('#toast').innerText.includes('resume now')")
        return await page.inner_text("#toast")
    assert "1 job that waited for it can go on once you carry on with the queue." in _page(desk, body)


def test_what_is_being_typed_is_never_folded_away_nor_lost(srv, desk):
    """An answer given on another card while the person types theirs here."""
    job_id = _stopped(srv, desk, "Example Fab", [_ask(START), _ask(WEEKENDS, YES_NO), _ask(WELD)])

    async def body(page):
        await page.type(f'{CARD} input[data-q="{WELD}"]', "3")
        await page.type(f'{CARD} input[data-q="{START}"]', "In a w")
        for label, said in ((START, "At once"), (WEEKENDS, "Yes")):
            config.save_answer(label, said)
        await page.evaluate("refresh()")
        await page.wait_for_selector(f"{CARD} details.before")
        await page.keyboard.type("eek")
        return (await page.input_value(f'{CARD} input[data-q="{START}"]'),
                await page.input_value(f'{CARD} input[data-q="{WELD}"]'),
                await _seen(page, f"{CARD} details.before summary"))
    assert _page(desk, body) == ("In a week", "3", ["1 more is answered from before. See it"])
    assert desk.applier.runs[job_id].status == "needs_you"


def test_a_card_stopped_for_something_else_folds_its_answered_questions_too(srv, desk):
    config.save_answer(START, "At once")
    _wants_resume(srv, desk, asks=[_ask(START)], files=[{"label": "Please upload a writing sample.*", "kind": "file"}])

    async def body(page):
        await page.wait_for_selector(f"{CARD} details.before")
        return (await _seen(page, f"{CARD} details.before summary"), await _seen(page, ASKED),
                await page.evaluate("turnsSaid(turns())"), await _seen(page, f"{CARD} .trow .acts button"))
    line, asked, turns, row = _page(desk, body)
    assert line == ["1 is answered from before. See it"] and asked == [] and "question" not in turns, turns
    assert "Answer" not in row


@pytest.mark.parametrize("hint, like", [("dd/mm/yyyy", "31/01/2027"), ("mm/dd/yyyy", "01/04/2027")])
def test_a_date_box_is_asked_in_its_own_order(srv, desk, hint, like):
    """Where the site reads the day first, a hint in the US order had 3 May typed for March 5."""
    _stopped(srv, desk, "Example Fab", [{**_ask(START), "date": hint}])

    async def body(page):
        return await page.get_attribute(f'{CARD} input[data-q="{START}"]', "placeholder")
    assert _page(desk, body) == f"a date, like {like}"

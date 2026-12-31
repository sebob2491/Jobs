"""Cornerstone's application reads the resume and adds skill rows of its own guessing, each with a required "Type*"
list (Linde's and Matheson's, Dec 31). The desk never takes one out by itself: it asks each skill's level by name,
answers a certification of the profile's, and, on the person's word on the card alone, presses that row's own delete
once. Made-up pages only: the repo is public."""

import asyncio
import json
from pathlib import Path

import pytest
import yaml
from conftest import FIXTURES, browser_available, run
from test_pipeline import state, until

import job_apply.pipeline as pipeline
import job_apply.pipeline_filling as pipeline_filling
from job_apply.desk import Desk
from job_apply.pipeline import Applier

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

PAGE = (FIXTURES / "site" / "csod-skills.html").read_text(encoding="utf-8")
CSOD = "https://example.csod.com/ux/ats/careersite/1/requisition/9/application"


@pytest.fixture
def lists(job_apply_home):
    """A profile that lists one skill and one certification."""
    path = Path(job_apply_home) / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile.update(skills=["Soldering"], certifications=["Forklift Operator"])
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")


def _stopped(srv, address, then=None, html=PAGE, hook=None):
    """The job at `address` driven until it waits for the person; `then` looks at it there."""
    job = srv.add_job(url=address, title="Account Manager", company="Example Gas")["job"]
    applier = Applier(srv)
    if hook:
        hook(applier)

    async def handler(route):
        await route.fulfill(status=200, content_type="text/html", body=html)

    async def go():
        await srv.browser.page()
        await srv.browser._ctx.route("https://example.csod.com/**", handler)
        await srv.browser._ctx.route("https://example.com/**", handler)
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            first = await _seen(r)
            after = await then(applier, r) if then else None
            return r, first, after
        finally:
            await applier.stop()

    return run(go())


async def _seen(r):
    return await r.page.evaluate("() => ({rows: [...document.querySelectorAll('#rows > div')].map((d) => "
                                 "[d.querySelector('input').value, d.querySelector('select').value]), "
                                 "pressed: window.pressed})")


def _named(r):
    return [(q["label"], q.get("skill_row")) for q in r.questions]


async def _take_out(applier, r, name="Desk"):
    """The person picks "take it out" for that row on the card (what desk.html sends), and the job goes on."""
    desk = Desk(applier.srv)
    q = next(q for q in r.questions if q.get("skill_row") == name)
    key = f" | {q['label']} |  | {q['row_text']}"
    assert desk._take_answers(r, [{"label": key, "value": pipeline.TAKE_OUT, "remember": True}]) is None
    assert desk._answered(r, q, None, {})
    applier.enqueue(r.job_id, front=True)
    await until(lambda: r.status not in ("queued", "running"), about=state(r))
    return await _seen(r)


@pytest.fixture
def still(monkeypatch):
    monkeypatch.setattr(pipeline, "HANDS_STILL", 0.3)


def test_the_desk_takes_no_row_out_by_itself_and_asks_each(srv, lists):
    r, first, _ = _stopped(srv, CSOD)
    assert first["pressed"] == [] and len(first["rows"]) == 4, (first, r.log)
    assert first["rows"][2] == ["Forklift Operator", "Certification / License"]
    assert _named(r) == [("Type*", "Desk"), ("Type*", "Soldering"), ("Type*", "Electrical Engineering")], r.log
    assert all(q.get("take_out") for q in r.questions), r.questions
    assert "for this application only" in r.reason and "remembers" not in r.reason, r.reason


def test_the_persons_word_takes_that_row_out_once_and_keeps_nothing(srv, lists, still, job_apply_home):
    r, first, after = _stopped(srv, CSOD, _take_out)
    assert after["pressed"] == ["Delete Desk"], (after, r.log)
    assert [row[0] for row in after["rows"]] == ["Soldering", "Forklift Operator", "Electrical Engineering"]
    assert "took a row out of Skills / Certifications, as you chose on the card" in r.log, r.log
    assert [name for _, name in _named(r)] == ["Soldering", "Electrical Engineering"], r.log
    kept = Path(job_apply_home) / "answers.yaml"
    assert not kept.exists() or "take it out" not in kept.read_text(encoding="utf-8")
    assert pipeline.TAKE_OUT not in r.once.values()
    # (the row's words are on its card alone)
    assert not any("Desk" in line for line in r.log) and "Desk" not in r.reason, (r.log, r.reason)
    assert {"Desk", "Soldering"} <= Applier._report_hidden(r)


@pytest.mark.parametrize("address", [CSOD + "?loose", "https://example.com/apply"])
def test_no_take_out_where_the_row_has_no_delete_of_its_own_or_off_cornerstone(srv, lists, address):
    r, first, _ = _stopped(srv, address)
    assert first["pressed"] == [] and not any(q.get("take_out") for q in r.questions), r.questions
    q = r.questions[0]
    with pytest.raises(ValueError):
        Desk(srv)._take_answers(r, [{"label": f" | {q['label']} |  | {q['row_text']}", "value": pipeline.TAKE_OUT}])
    assert not r.take_out and pipeline.TAKE_OUT not in r.once.values()


@pytest.mark.parametrize("inside", [False, True])
def test_a_pages_only_other_delete_is_not_a_rows(srv, lists, inside):
    """A row with no delete of its own, and a saved one drawn as words with the page's only delete."""
    saved = ('<div id="saved"><p>Welding, Skill - Advanced</p><a href="javascript:void(0)" role="button" '
             """onclick="window.pressed.push('saved')">"""
             "Delete Skills / Certifications</a></div>")
    html = PAGE.replace("if (!loose) row.append(deleter(i));", "").replace(
        "['Desk', 'Soldering', 'Forklift Operator', 'Electrical Engineering']", "['Desk']")
    html = html.replace('<div id="rows"></div>', f'<div><div id="rows"></div>{saved}</div>' if inside
                        else f'<div id="rows"></div>{saved}')
    r, first, _ = _stopped(srv, CSOD, html=html)
    assert first["pressed"] == [], (first, r.log)
    assert [name for _, name in _named(r)] == ["Desk"] and not r.questions[0].get("take_out"), r.questions


def test_a_list_redrawn_before_the_press_takes_nothing_wrong(srv, lists, still, monkeypatch):
    def hook(applier):
        real = applier.srv.browser.take_out_row

        async def sorted_first(*args):
            page = next(iter(applier.runs.values())).page
            await page.evaluate("() => { list.sort((a, b) => a.name < b.name ? 1 : -1); draw(); }")
            return await real(*args)

        monkeypatch.setattr(applier.srv.browser, "take_out_row", sorted_first)

    r, _, after = _stopped(srv, CSOD, _take_out, hook=hook)
    assert after["pressed"] == [] and len(after["rows"]) == 4, (after, r.log)
    assert any("isn't as your card showed it" in line for line in r.log), r.log


def test_a_window_the_press_opens_is_the_persons_and_the_delete_is_pressed_once(srv, lists, still):
    html = PAGE.replace("a.onclick = () => remove(i);", """a.onclick = () => { window.pressed.push('ask');
      const d = document.createElement('div'); d.setAttribute('role','dialog'); d.setAttribute('aria-modal','true');
      d.innerHTML = '<h2>Delete ' + list[i].name + '?</h2><button type=button>Yes, delete</button>'
        + '<button type=button>Cancel</button>';
      document.body.append(d); };""")
    r, _, after = _stopped(srv, CSOD, _take_out, html=html)
    assert after["pressed"] == ["ask"] and len(after["rows"]) == 4, (after, r.log)
    assert r.status == "needs_you" and "a window opened over the form (its buttons: Yes, delete, Cancel)" in r.reason
    assert "Desk" not in r.reason


def test_a_slow_delete_is_waited_for(srv, lists, still):
    html = PAGE.replace("a.onclick = () => remove(i);", "a.onclick = () => setTimeout(() => remove(i), 700);")
    r, _, after = _stopped(srv, CSOD, _take_out, html=html)
    assert after["pressed"] == ["Delete Desk"] and len(after["rows"]) == 3, (after, r.log)
    assert any("took a row out" in line for line in r.log), r.log


def test_nothing_is_pressed_while_the_person_is_at_work_in_the_page(srv, lists, still, monkeypatch):
    monkeypatch.setattr(pipeline, "HANDS_WAIT", 1)
    listen = pipeline_filling.Hands.listen
    typing = []

    async def type_on(hands):
        await listen(hands)

        async def keys():
            while True:
                await hands.tab.keyboard.press("Shift")
                await asyncio.sleep(0.1)

        typing.append(asyncio.create_task(keys()))

    monkeypatch.setattr(pipeline_filling.Hands, "listen", type_on)
    r, _, after = _stopped(srv, CSOD, _take_out)
    assert after["pressed"] == [] and "You were at work in the page" in r.reason, (after, r.reason, r.log)
    assert r.take_out  # (still their word: it goes on their Carry on)


TWIN_PAGE = """<!doctype html><title>Apply</title><h1>Application</h1><form onsubmit="return false"><h2>Tools</h2>
<div><label for=a>Tool</label><input id=a value="Lathe"><label for=b>Your level*</label><select id=b required>
<option value=""></option><option>High</option><option>Low</option></select></div>
<div><label for=c>Tool</label><input id=c value="Router"><label for=n>Notes</label><input id=n>
<label for=e>Your level</label><select id=e><option value=""></option><option>High</option><option>Low</option></select>
</div><button type=button>Next</button></form><div id=rows></div><script>window.pressed = []</script>"""


@pytest.mark.parametrize("bare", [False, True])
def test_an_answer_never_goes_into_the_box_beside_the_one_asked(srv, job_apply_home, bare):
    r, _, _ = _stopped(srv, "https://example.com/apply", html=TWIN_PAGE)
    q = r.questions[0]
    assert len(r.questions) == 1 and q["twin"] and q["alike"] == 2, r.questions
    label = q["label"] if bare else f"{q.get('section') or ''} | {q['label']} |  | "
    with pytest.raises(ValueError):
        Desk(srv)._take_answers(r, [{"label": label, "value": "High", "remember": True}])
    assert not r.once and not (Path(job_apply_home) / "answers.yaml").exists()


def test_each_row_is_told_apart_on_the_card_and_takes_its_own_answer(srv, lists, monkeypatch):
    """The cause on any page: the plan's question lost what told one "Type*" from another, so the card asked it three
    times over and an answer never found its box."""
    async def answer(applier, r):
        desk = Desk(srv)
        picks = ["Skill - Advanced", "Skill - Beginner", "Skill - Intermediate"]
        desk._take_answers(r, [{"label": f" | {q['label']} |  | {q['row_text']}", "value": v}
                               for q, v in zip(r.questions, picks)])
        applier.enqueue(r.job_id, front=True)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        return await _seen(r)

    r, first, after = _stopped(srv, "https://example.com/apply", answer)
    assert [row[1] for row in after["rows"]] == ["Skill - Advanced", "Skill - Beginner", "Certification / License",
                                                 "Skill - Intermediate"], (after, r.log)


def test_the_cards_question_names_the_skill(srv, lists):
    from job_apply import desk as desk_module

    r, _, _ = _stopped(srv, "https://example.com/apply")
    page_file = Path(desk_module.__file__).parent / "static" / "desk.html"

    async def draw():
        page = await srv.browser.page()
        await page.goto(page_file.as_uri())
        qs = [*r.questions, {**r.questions[0], "take_out": True}]
        return await page.evaluate("(qs) => qs.map((q, i) => question(1, q, i, true, 'Example Gas'))", qs)

    drawn, *_, offered = run(draw())
    assert f"<option>{pipeline.TAKE_OUT}</option>" in offered, offered
    assert "your level at “Desk”" in drawn and "data-remember" not in drawn, drawn
    assert pipeline.placed_key(r.questions[0]) != pipeline.placed_key(r.questions[1])


def test_a_real_cornerstone_rows_delete_is_told_as_its_own(srv):
    """Matheson's saved page (scrubbed), its skill boxes named: each row's delete is its own, never Education's."""
    saved = (FIXTURES / "live" / "pipeline-matheson.html").read_text(encoding="utf-8")

    async def read():
        page = await srv.browser.page()

        async def handler(route):
            await route.fulfill(status=200, content_type="text/html", body=saved)

        await srv.browser._ctx.route("https://example.csod.com/**", handler)
        await page.goto(CSOD)
        await page.evaluate("""() => [...document.querySelectorAll('input[id^="$resume-field_2_"]')]
            .forEach((e, i) => { e.value = 'Skill ' + 'ABC'[i]; })""")
        return await srv.inspect_form(include_dropdown_options=False)

    rows = [f for f in run(read())["fields"] if f.get("skill_row")]
    assert [f.get("take_out") for f in rows] == [True, True, True], rows


def test_the_desks_page_state_still_reads_with_a_skill_row_on_a_card(srv, lists):
    r, _, _ = _stopped(srv, CSOD)
    assert r.skill_words and not {"take_out", "took_out", "skill_words"} & set(json.loads(json.dumps(r.public())))


def test_two_rows_chosen_both_go_one_press_each(srv, lists, still):
    async def both(applier, r):
        desk = Desk(applier.srv)
        desk._take_answers(r, [{"label": f" | {q['label']} |  | {q['row_text']}", "value": pipeline.TAKE_OUT}
                               for q in r.questions if q["skill_row"] != "Soldering"])
        applier.enqueue(r.job_id, front=True)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        return await _seen(r)

    r, _, after = _stopped(srv, CSOD, both)
    assert after["pressed"] == ["Delete Desk", "Delete Electrical Engineering"], (after, r.log)
    assert [row[0] for row in after["rows"]] == ["Soldering", "Forklift Operator"], after

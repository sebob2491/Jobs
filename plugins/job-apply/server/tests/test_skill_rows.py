"""Cornerstone's application reads the resume and adds skill rows of its own guessing, each with a required "Type*"
list (Linde's and Matheson's, Dec 31). The desk never takes one out by itself: it asks each skill's level by name,
answers a certification of the profile's, and, on the person's word on the card alone, presses that row's own delete
once. Made-up pages only: the repo is public."""

import asyncio
import json
import re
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
    assert r.reason.count(pipeline.SITE_ADDS) == 1 and "may have added these skills" in r.reason, r.reason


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
    assert ("have added these skills" in r.reason) == ("csod.com" in address), r.reason  # (said only where it's known)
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
    assert (r.status, r.code) == ("needs_you", "skill_theirs"), (r.status, r.code)
    assert "the site opened a window (its buttons: Yes, delete, Cancel)" in r.reason and "Desk" not in r.reason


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
    assert r.code == "skill_theirs"
    assert r.take_out  # (still their word: it goes on their Carry on)


def _named_page(names):
    return PAGE.replace("['Desk', 'Soldering', 'Forklift Operator', 'Electrical Engineering']", json.dumps(names))


async def _give(applier, r, picks):
    """The person's pick for each named row on one card, sent as desk.html sends it, and the job goes on."""
    note = Desk(applier.srv)._take_answers(r, [
        {"label": f" | {q['label']} |  | {q['row_text']}", "value": picks[q["skill_row"]]}
        for q in r.questions if q.get("skill_row") in picks])
    applier.enqueue(r.job_id, front=True)
    await until(lambda: r.status not in ("queued", "running"), about=state(r))
    return note, await _seen(r)


def test_two_rows_out_and_a_level_all_on_the_one_carry_on(srv, lists, still):
    async def then(applier, r):
        return await _give(applier, r, {"Desk": pipeline.TAKE_OUT, "Soldering": "Skill - Advanced",
                                        "Electrical Engineering": pipeline.TAKE_OUT})

    r, _, (note, after) = _stopped(srv, CSOD, then)
    assert after == {"rows": [["Soldering", "Skill - Advanced"], ["Forklift Operator", "Certification / License"]],
                     "pressed": ["Delete Desk", "Delete Electrical Engineering"]}, (after, r.reason, r.log)
    assert note is None and sum("took a row out" in line for line in r.log) == 2 and not r.questions, r.log


LONG = "A" * 79 + " bcdef"  # (cut at 80 characters on the card)


@pytest.mark.parametrize("names,out", [
    (["C", "C#", "Desk"], "C#"), (["C", "C#", "Desk"], "C"), (["\u673a\u68b0", "\u710a\u63a5"], "\u710a\u63a5"),
    (["Excel*", "Welding"], "Excel*"), (["Tools: Lathe:", "Welding"], "Tools: Lathe:"), ([LONG, "Welding"], LONG)])
def test_a_row_is_told_by_its_name_whatever_the_name_holds(srv, lists, still, names, out):
    """Every other row given a level, and that one taken out, on the one card."""
    async def then(applier, r):
        return await _give(applier, r, {q["skill_row"]: pipeline.TAKE_OUT if out.startswith(q["skill_row"])
                                        and len(q["skill_row"]) >= min(len(out), 80) else "Skill - Beginner"
                                        for q in r.questions})

    r, _, (_, after) = _stopped(srv, CSOD, then, html=_named_page(names))
    assert after["pressed"] == [f"Delete {out}"], (after, r.reason, r.log)
    assert after["rows"] == [[n, "Skill - Beginner"] for n in names if n != out], (after, r.log)
    assert any("took a row out" in line for line in r.log), (r.reason, r.log)


def test_a_row_that_draws_one_more_box_leaves_each_told_apart(srv, lists, still):
    html = PAGE.replace("row.querySelector('select').onchange = (e) => { list[i].type = e.target.value; };", """
      row.querySelector('select').onchange = (e) => { list[i].type = e.target.value;
        if (e.target.value.startsWith('Cert')) { const more = document.createElement('span');
          more.innerHTML = `<label for="x${i}">Expiration</label><input id="x${i}">`; row.append(more); } };""")

    async def then(applier, r):
        return await _give(applier, r, {"Desk": "Skill - Beginner", "Soldering": "Skill - Advanced",
                                        "Electrical Engineering": "Skill - Beginner"})

    r, _, (_, after) = _stopped(srv, CSOD, then, html=html)
    assert [row[1] for row in after["rows"]] == ["Skill - Beginner", "Skill - Advanced", "Certification / License",
                                                 "Skill - Beginner"], (after, r.log)


def test_a_skill_still_listed_is_said_in_plain_words_with_a_code_of_its_own(srv, lists, still, monkeypatch):
    from job_apply import formseen

    monkeypatch.setattr(pipeline_filling, "ROW_GONE_WAIT", 1)
    html = PAGE.replace("a.onclick = () => remove(i);", "a.onclick = () => window.pressed.push('asked');")
    r, _, after = _stopped(srv, CSOD, _take_out, html=html)
    assert after["pressed"] == ["asked"] and r.code == "skill_theirs", (after, r.code)
    assert "The desk pressed Delete beside the skill you chose, but the skill is still listed. Delete it yourself in " \
           "the desk's browser window, then press Carry on here." in r.reason, r.reason
    assert not {"skill_theirs"} & (formseen.DESK_FAULTS | pipeline.CORRECTABLE)


def test_the_empty_name_box_of_one_row_takes_its_answer(srv, lists):
    """The other rows' name boxes are filled already: the answer can go nowhere else."""
    async def then(applier, r):
        q = next(q for q in r.questions if q["label"].startswith("Skill"))
        assert Desk(srv)._take_answers(r, [{"label": f" | {q['label']} |  | ", "value": "Rigging"}]) is None
        applier.enqueue(r.job_id, front=True)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        return await _seen(r)

    r, _, after = _stopped(srv, CSOD, then, html=_named_page(["Desk", "", "Welding"]))
    assert [row[0] for row in after["rows"]] == ["Desk", "Rigging", "Welding"], (after, r.log)


def _levels(required, chosen):
    """Two rows with no words of their own, the second's level as given, and one other question."""
    def level(i, need, on=""):
        return (f'<div><label for={i}>Your level{"*" if need else ""}</label>'
                f'<select id={i} {"required" if need else ""}><option value=""></option>'
                f'<option>High</option><option {on}>Low</option></select></div>')
    return (f'<!doctype html><title>Apply</title><h1>Application</h1><form onsubmit="return false"><h2>Tools</h2>'
            f'{level("a", True)}{level("b", required, "selected" if chosen else "")}<label for=z>How do you like the '
            'trade?*</label><input id=z required><button type=button>Next</button></form><div id=rows></div>'
            '<script>window.pressed = []</script>')


@pytest.mark.parametrize("required,chosen,went", [(True, True, ["High", "Low", "a lot"]),
                                                  (False, False, ["", "", "a lot"])])
def test_only_a_box_the_answer_would_go_in_counts_as_its_twin(srv, job_apply_home, required, chosen, went):
    """On any site: a twin answered already takes no answer, so this one's is told apart; an empty optional twin would,
    so it's refused, and the card's other answers go in all the same."""
    async def then(applier, r):
        note = Desk(srv)._take_answers(r, [
            {"label": f"{q.get('section') or ''} | {q['label']} |  | " if q.get("twin") else q["label"],
             "value": "High" if q.get("twin") else "a lot", "remember": False} for q in r.questions])
        applier.enqueue(r.job_id, front=True)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        return note, await r.page.evaluate("() => [a.value, b.value, z.value]")

    r, _, (note, after) = _stopped(srv, "https://example.com/apply", then, html=_levels(required, chosen))
    assert after == went, (after, note, r.log)
    assert (note is None) if chosen else ("can't tell those rows apart" in note and "Your level" in note), note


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


def test_a_long_name_is_cut_between_characters_never_through_one(srv, lists, still):
    """Cut at 80 through an emoji, half of it is no text at all: the card's question couldn't be sent to the page."""
    name = "A" * 79 + "\U0001f600 and more"

    async def then(applier, r):
        assert r.questions[0]["skill_row"] == name[:80] and json.dumps(r.questions, ensure_ascii=False).encode()
        return await _give(applier, r, {name[:80]: pipeline.TAKE_OUT, "Lathe": "Skill - Beginner"})

    r, _, (_, after) = _stopped(srv, CSOD, then, html=_named_page([name, "Lathe"]))
    assert after == {"rows": [["Lathe", "Skill - Beginner"]], "pressed": [f"Delete {name}"]}, (after, r.reason, r.log)


@pytest.mark.parametrize("answered", [False, True])
def test_no_other_row_is_deleted_under_a_window_the_desk_doesnt_know(srv, lists, still, monkeypatch, answered):
    """The first delete opens a window with nothing that says it's one: the second row's delete, still there under it,
    is never pressed until the first row is gone."""
    monkeypatch.setattr(pipeline_filling, "ROW_GONE_WAIT", 1)
    html = PAGE.replace("a.onclick = () => remove(i);", """a.onclick = () => {
      window.pressed.push('ask ' + list[i].name);
      const d = document.createElement('div'); d.id = 'over'; d.style = 'position:fixed;inset:0;background:#fff';
      d.innerHTML = '<p>Are you sure?</p>';
      d.onclick = () => { d.remove(); remove(i); }; document.body.append(d); };""")

    async def then(applier, r):
        await _give(applier, r, {"Desk": pipeline.TAKE_OUT, "Electrical Engineering": pipeline.TAKE_OUT})
        assert r.code == "skill_theirs" and "still listed" in r.reason, r.reason
        if answered:
            await r.page.evaluate("() => over.click()")
        applier.enqueue(r.job_id, front=True)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        return await _seen(r)

    r, _, after = _stopped(srv, CSOD, then, html=html.replace("'Soldering',", "'Desk work', 'Soldering',"))
    if answered:  # (the first gone, as they said in its window: the second is theirs to go as well)
        assert after["pressed"] == ["ask Desk", "Delete Desk", "ask Electrical Engineering"], (after, r.log)
        return
    assert after["pressed"] == ["ask Desk"], (after, r.log)
    assert {name for _, name in _named(r)} == {"Desk", "Desk work", "Soldering", "Electrical Engineering"}
    assert not any(q.get("take_out") for q in r.questions) and not r.take_out
    assert "it is still listed, so it took out no other" in r.reason, r.reason


# made-up rows a resume reader might guess: words, the person's own jobs, schools and degree, and what the profile lists
GUESSED = ["chicken", "materials", "worker", "Desk", "Ladder", "window", "paper", "marble", "kettle", "orange",
           "meadow", "bicycle", "lantern", "harbor", "pencil", "anchor", "violin", "copper", "Soldering"]
PAST = ["Field Engineer", "Acme Semiconductor", "State University", "BS Electrical Engineering"]


@pytest.fixture
def past(job_apply_home, lists):
    path = Path(job_apply_home) / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["work_history"] = [{"title": "Field Engineer", "company": "Acme Semiconductor", "start": "2020-01",
                                "end": "2024-01"}]
    profile["education_history"] = [{"school": "State University", "degree": "BS", "major": "Electrical Engineering"}]
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")


def _many(host="https://example.csod.com/ux/ats/careersite/1/requisition/9/application", stuck=""):
    from urllib.parse import quote
    return f"{host}?rows={quote('|'.join([*GUESSED, *PAST]))}" + (f"&stuck={quote(stuck)}" if stuck else "")


async def _press_on_card(applier, r, *presses):
    """The card as the desk's page draws it, its block's buttons pressed, then its answers sent as its own button
    sends them. What the card showed."""
    from job_apply import desk as desk_module

    desk = Desk(applier.srv)
    public = r.public()
    public["skill_block"] = pipeline_filling.skill_block(public["questions"], desk_module.config.Profile.load())
    page = await applier.srv.browser._ctx.new_page()
    await page.goto((Path(desk_module.__file__).parent / "static" / "desk.html").as_uri())
    await page.evaluate("""(r) => {
        const qs = r.questions;
        document.body.innerHTML = '<form data-answer="1">' + askedHtml(r, qs, qs.map((q, i) =>
          `<div class="asked" data-asked="${i}">${question(1, q, i, true, 'Example Gas')}</div>`)) + '</form>';
    }""", public)
    shown = await page.evaluate("() => ({legend: document.querySelector('legend').textContent, open: "
                                "document.querySelectorAll('details[open]').length, chosen: "
                                "[...document.querySelectorAll('select')].filter((s) => s.value).length, text: "
                                "document.querySelector('form').textContent})")
    for name in presses:
        button = page.get_by_role("button", name=name)
        await button.focus()
        await page.keyboard.press("Enter")
    answers = await page.evaluate("() => [...document.querySelectorAll('[data-q]')].filter((e) => e.value)"
                                  ".map((e) => ({label: e.dataset.q, value: e.value, remember: true}))")
    await page.close()
    assert desk._take_answers(r, answers) is None
    applier.enqueue(r.job_id, front=True)
    await until(lambda: r.status not in ("queued", "running"), about=state(r), timeout=120)
    return shown, await _seen(r)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "HANDS_STILL", 0.05)
    monkeypatch.setattr(pipeline, "WAIT_STEP", 0.05)


def test_many_skill_rows_are_one_block_taken_out_and_given_a_level_on_the_persons_press(srv, past, quick,
                                                                                        job_apply_home):
    async def both(applier, r):
        return await _press_on_card(applier, r, "Take these out", re.compile("^Take out all"))

    r, first, (shown, after) = _stopped(srv, _many(), both)
    assert first["pressed"] == [] and len(first["rows"]) == 23, (first, r.log)
    assert shown["legend"] == "This site made 23 skills out of the resume and wants a level for each.", shown
    assert shown["open"] == 0 and shown["chosen"] == 0, shown  # (nothing is picked for them)
    assert "These look like your jobs or school, not skills" in shown["text"], shown
    # every row not in the profile's skills is gone, one press each
    assert [row[0] for row in after["rows"]] == ["Soldering"], (after, r.log)
    assert sorted(after["pressed"]) == sorted(f"Delete {n}" for n in [*GUESSED[:-1], *PAST]), after
    assert r.status == "needs_you" and [q["skill_row"] for q in r.questions] == ["Soldering"], (r.reason, r.log)
    kept = Path(job_apply_home) / "answers.yaml"
    assert not kept.exists() or "take it out" not in kept.read_text(encoding="utf-8")


def test_a_level_for_all_leaves_the_jobs_and_schools_and_taking_out_stops_at_the_first_that_stays(srv, past, quick,
                                                                                                  job_apply_home):
    async def press(applier, r):
        return await _press_on_card(applier, r, "Take these out", "Skill - Beginner")

    r, _, (_, after) = _stopped(srv, _many(stuck="Field Engineer"), press)
    assert after["pressed"] == ["Delete Field Engineer"], (after, r.log)
    assert "but the skill is still listed" in r.reason, (r.reason, r.log)  # (the rest wait, none pressed)
    assert dict(after["rows"])["chicken"] == "Skill - Beginner", after
    assert dict(after["rows"])["Acme Semiconductor"] == "", after
    kept = Path(job_apply_home) / "answers.yaml"
    assert not kept.exists() or "Skill - Beginner" not in kept.read_text(encoding="utf-8")


def test_on_a_page_of_no_known_system_the_block_gives_levels_and_offers_no_delete(srv, past, quick):
    async def press(applier, r):
        return await _press_on_card(applier, r, "Skill - Intermediate")

    r, _, (shown, after) = _stopped(srv, _many("https://example.com/apply"), press)
    assert shown["legend"] == "This page has 23 skill rows that each want a level.", shown
    assert "Take " not in shown["text"], shown
    levels = dict(after["rows"])
    assert after["pressed"] == [] and levels["chicken"] == "Skill - Intermediate", (after, r.log)
    assert levels["State University"] == "", after


def test_claude_is_told_the_block_in_the_cards_words(srv, past):
    from job_apply import hand_over

    async def told(applier, r):
        desk = Desk(applier.srv)
        desk.applier = applier
        return hand_over.now(desk, r.job_id), hand_over.now(desk)

    r, _, (one, every) = _stopped(srv, _many(), told)
    block = one["skill_block"]
    assert block == every["needs_you"][0]["skill_block"], (one, every)
    assert block["said"] == "This site made 23 skills out of the resume and wants a level for each.", block
    assert block["Give all still unanswered the same level"][0] == "Skill - Advanced", block
    assert block["These look like your jobs or school, not skills"] == len(PAST), block
    assert block["Take out all that aren't in my profile's skills"] == 22 - len(PAST), block  # (never counted twice)
    assert "chicken" not in json.dumps(one), one  # (a row's words are on its card alone)


def test_a_bulk_take_out_stops_at_a_row_that_changed_since_the_card(srv, past, quick):
    async def press(applier, r):
        await r.page.fill("#s19", "Renamed")
        return await _press_on_card(applier, r, "Take these out")

    r, _, (_, after) = _stopped(srv, _many(), press)
    assert after["pressed"] == [] and "took out no other" in r.reason, (after, r.reason, r.log)


def test_the_card_names_what_its_buttons_take_out_and_a_redraw_keeps_what_was_chosen(srv, past, quick):
    import copy

    from job_apply import desk as desk_module

    async def look(applier, r):
        public = r.public()
        public.update(title="T", company="C")
        public["skill_block"] = pipeline_filling.skill_block(public["questions"], desk_module.config.Profile.load())
        block = public["skill_block"]
        assert not set(block["unlisted"]) & set(block["history"]), block
        assert not any(o.lower().startswith(("certification", "license")) for o in block["levels"]), block
        redrawn = copy.deepcopy(public)
        redrawn["skill_block"]["unlisted"] = block["unlisted"][1:]  # (a skill added in Settings meanwhile)
        page = await applier.srv.browser._ctx.new_page()
        await page.goto((Path(desk_module.__file__).parent / "static" / "desk.html").as_uri())
        seen = await page.evaluate("""([a, b]) => {
            state = {settings: {}, mail: {}, listings: [], others: []};
            mailOffer = () => '';
            const box = document.createElement('div'); document.body.append(box);
            const draw = (r) => patch(box, [taskCard(r, 'needs')]);
            draw(a);
            const before = box.querySelector('[data-skillblock]').textContent;
            const level = [...box.querySelectorAll('[data-skill-kind=level]')][0];
            [...box.querySelectorAll('[data-skill-kind=out]')].find((x) => /^Take out all/.test(x.textContent)).click();
            [...box.querySelectorAll('[data-skill-rows-list]')].at(-1).open = true;
            const now = () => ({set: [...box.querySelectorAll('[data-skillblock] select')].map((s) => s.value),
              open: [...box.querySelectorAll('[data-skill-rows-list]')].map((d) => d.open),
              did: box.querySelector('[data-skill-did]').textContent});
            const one = now(); draw(b); return {before, one, two: now()};
        }""", [public, redrawn])
        await page.close()
        return block, seen

    _, _, (block, seen) = _stopped(srv, _many(), look)
    assert "It takes out" in seen["before"] or "Which " in seen["before"], seen["before"]
    assert "chicken" in seen["before"] and "takes a few minutes" in seen["before"], seen["before"]
    assert "chicken" in seen["one"]["did"], seen["one"]
    assert seen["two"] == seen["one"] and any(seen["two"]["set"]), seen

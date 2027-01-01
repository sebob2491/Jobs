"""An answer the person gives on a card goes in the box the card asked, on any site: never in another with the same
words that the site or the person drew since, that was emptied since, or that the card didn't ask about. Where which is
which can't be told any more the box is asked (again only where the card can say which one it means), and at the latest
the second time it's said to be theirs to fill in the browser. Made-up pages only: the repo is public."""

from pathlib import Path

import pytest
from conftest import browser_available, run
from test_pipeline import state, until
from test_skill_rows import _stopped

from job_apply import config, pipeline
from job_apply.desk import Desk
from job_apply.pipeline import placed_key

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

SITE = "https://example.com/apply"
ALL = "() => Object.fromEntries([...document.querySelectorAll('#f select, #f input')].map((s) => [s.id, s.value]))"
SAID = ("The form now has more than one “Proficiency” box, and the desk can't tell them apart. Fill it in yourself in "
        "the desk's browser window, then press Carry on.")


def _choice(i, label, choices, chosen="", need=True):
    options = "".join(f'<option{" selected" if c == chosen else ""}>{c}</option>' for c in choices)
    return (f'<label for={i}>{label}{"*" if need else ""}</label><select id={i} {"required" if need else ""}>'
            f'<option value=""></option>{options}</select>')


def _language(i, language="", level=""):
    return (f'<div class=row>{_choice(f"l{i}", "Language", ["English", "Spanish", "German"], language)}'
            f'{_choice(f"p{i}", "Proficiency", ["Fluent", "Basic"], level)}</div>')


def _page(body, script="", heading="<h2>Languages</h2>"):
    return (f'<!doctype html><title>Apply</title><h1>Application</h1><form id=f onsubmit="return false">{heading}'
            f'<div id=list>{body}</div><button type=button>Next</button></form><div id=rows></div>'
            f'<script>window.pressed = []; {script}</script>')


TWO = _language(1, "English", "Fluent") + _language(2, "Spanish")
GERMAN = f"() => list.insertAdjacentHTML('beforeend', `{_language(3, 'German')}`)"
SPANISH = f"() => list.insertAdjacentHTML('beforeend', `{_language(4, 'Spanish')}`)"
NEW_ROW = (f"list.addEventListener('change', () => {{ if (!window.l3) list.insertAdjacentHTML('beforeend', "
           f"`{_language(3)}`); }});")


def _as_sent(r, q):
    """The answer's label as desk.html sends it."""
    many = [x["label"] for x in r.questions].count(q["label"]) > 1
    if not many and not q.get("twin"):
        return q["label"]
    return f"{q.get('section') or ''} | {q['label']} | {q.get('sublabel') or ''}" + (
        f" | {q.get('row_text') or ''}" if q.get("twin") else "")


def _answer(srv, r, value, label="Proficiency"):
    return Desk(srv)._take_answers(r, [{"label": _as_sent(r, q), "value": value, "remember": False}
                                       for q in r.questions if q["label"].startswith(label)])


async def _carry_on(applier, r):
    applier.enqueue(r.job_id, front=True)
    await until(lambda: r.status not in ("queued", "running"), about=state(r))
    return await r.page.evaluate(ALL)


def _asks_the_one_after(r, before):
    """The card asks for the level once more, of the one box left empty, and says which it is."""
    asked = [(q.get("after"), q["alike"]) for q in r.questions
             if q["label"] == "Proficiency*" and not q.get("in_browser")]
    return asked == [(before, 1)] and r.need == "questions"


def _theirs(srv, r):
    """The card says the level is theirs to fill in the browser, and takes no answer for it."""
    assert SAID in r.reason and all(q["in_browser"] for q in r.questions if q["label"] == "Proficiency*"), r.reason
    with pytest.raises(ValueError, match="can't tell those rows apart"):
        _answer(srv, r, "Basic")
    return True


def test_a_row_the_site_draws_once_one_is_answered_is_asked(srv, job_apply_home):
    async def then(applier, r):
        assert _answer(srv, r, "Fluent") is None
        after = await _carry_on(applier, r)
        assert (after["p2"], after["p3"]) == ("Fluent", ""), (after, r.log)
        return _theirs(srv, r)

    r, _, _ = _stopped(srv, SITE, then, html=_page(TWO, NEW_ROW))
    assert [q["label"] for q in r.questions] == ["Language*", "Proficiency*"]
    # (what is asked of the rest of the card goes on as ever)
    assert r.reason.startswith("1 question your profile doesn't answer. Answer it here") and r.need == "questions"


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("rows,heading", [(TWO, "<h2>Languages</h2>"), (_language(2, "Spanish"), "<h2>Languages</h2>"),
                                          (_language(2, "Spanish"), "")])
def test_a_row_the_person_adds_never_takes_the_answer_given_for_another(srv, job_apply_home, before, rows, heading):
    """Two rows, or one alone as the card asked it, and one more before the answer or before a later Carry on."""
    async def then(applier, r):
        if before:
            await r.page.evaluate(GERMAN)
        assert _answer(srv, r, "Fluent") is None
        after = await _carry_on(applier, r)
        if not before:
            assert after["p2"] == "Fluent" and not r.questions, (after, r.log)
            await r.page.evaluate(GERMAN)
            after = await _carry_on(applier, r)
            # (never asked before, the only one empty, and told by its language: asked once, and it goes in that alone)
            assert (after["p2"], after["p3"]) == ("Fluent", "") and _asks_the_one_after(r, "Language: German"), (
                after, r.questions, r.log)
            assert _answer(srv, r, "Basic") is None
            after = await _carry_on(applier, r)
            assert (after["p2"], after["p3"]) == ("Fluent", "Basic") and not r.questions, (after, r.log)
            # (and never in a loop: one more such row is theirs)
            await r.page.evaluate(SPANISH)
            after = await _carry_on(applier, r)
            assert after["p4"] == "", (after, r.log)
        else:
            assert (after["p2"], after["p3"]) == ("", ""), (after, r.log)
        assert _theirs(srv, r) and r.need == "stuck"
        # (theirs once they fill it in: the job goes on from there, never the same card again)
        await r.page.evaluate("() => { for (const s of document.querySelectorAll('[id^=p]')) s.value ||= 'Basic'; }")
        return await _carry_on(applier, r)

    r, _, filled = _stopped(srv, SITE, then, html=_page(rows, heading=heading))
    assert filled["p3" if before else "p4"] == "Basic" and not r.questions, (filled, r.reason)


@pytest.mark.parametrize("before", [True, False])
def test_a_box_emptied_since_never_takes_the_answer_given_for_its_twin(srv, job_apply_home, before):
    async def then(applier, r):
        empty = "() => { p1.value = ''; }"
        if before:
            await r.page.evaluate(empty)
        assert _answer(srv, r, "Basic") is None
        after = await _carry_on(applier, r)
        if not before:
            assert after["p2"] == "Basic", (after, r.log)
            await r.page.evaluate(empty)
            after = await _carry_on(applier, r)
            # (the one never asked about, and told by its language: asked once, and its answer goes in it alone)
            assert (after["p1"], after["p2"]) == ("", "Basic"), (after, r.log)
            assert _asks_the_one_after(r, "Language: English") and _answer(srv, r, "Fluent") is None, r.questions
            after = await _carry_on(applier, r)
            assert (after["p1"], after["p2"]) == ("Fluent", "Basic") and not r.questions, (after, r.log)
            await r.page.evaluate("() => { p2.value = ''; }")  # (the other one emptied too: never in a loop)
            after = await _carry_on(applier, r)
        assert (after["p1"], after["p2"]) == ("" if before else "Fluent", ""), (after, r.log)
        _theirs(srv, r)

    _stopped(srv, SITE, then, html=_page(TWO))


def test_a_row_told_from_another_by_nothing_is_theirs_at_once(srv, job_apply_home):
    """Two rows for one language: the card couldn't say which it asks about."""
    async def then(applier, r):
        assert _answer(srv, r, "Fluent") is None
        await _carry_on(applier, r)
        await r.page.evaluate(SPANISH)
        after = await _carry_on(applier, r)
        assert (after["p2"], after["p4"]) == ("Fluent", ""), (after, r.log)
        _theirs(srv, r)

    _stopped(srv, SITE, then, html=_page(_language(2, "Spanish")))


LEVELS = _page("".join(f'<div>{_choice(i, "Your level", ["High", "Low"], need=False)}</div>' for i in ("a", "b")),
               heading="<h2>Tools</h2>")


@pytest.mark.parametrize("late", ["left empty", "unready"])
def test_every_card_counts_the_boxes_its_answer_would_go_in(srv, job_apply_home, late):
    """One required and one optional box with the same words, asked by a card the fill's own lap doesn't make."""
    need = "() => { a.required = true; }"

    def hook(applier):
        look = applier._look_over

        async def drawn(r, data, *args, **kw):
            out = await look(r, data, *args, **kw)
            await r.page.evaluate(need)
            return out

        applier._look_over = drawn
        if late == "left empty":  # (the lap's own card never sees it as required)
            stop = applier._stop_for_what_is_left
            applier._stop_for_what_is_left = lambda r, gaps, pending, *args: stop(r, gaps, [], *args)

    async def then(applier, r):
        if late == "unready":
            srv.browser.use_tab(r.page)
            data, _ = await applier._look()
            assert applier._unready(r, data) and r.code == "review_errors"
        assert [(q["twin"], q.get("alike")) for q in r.questions] == [(True, 2)], (r.code, r.questions)
        with pytest.raises(ValueError, match="can't tell those rows apart"):
            _answer(srv, r, "High", "Your level")
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=LEVELS, hook=hook)
    assert after == {"a": "", "b": ""} and not r.once, (after, r.log)


def test_an_answer_by_its_words_goes_in_the_section_the_card_asked(srv, job_apply_home):
    """The same words under two headings, one of them optional: the card asks one, and the other stays empty."""
    body = (f'<fieldset><legend>First tool</legend>{_choice("a", "Preferred level", ["High", "Low"])}</fieldset>'
            f'<fieldset><legend>Second tool</legend>{_choice("b", "Preferred level", ["High", "Low"], need=False)}'
            '</fieldset>')

    async def then(applier, r):
        assert _answer(srv, r, "High", "Preferred level") is None
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=_page(body, heading=""))
    assert after == {"a": "High", "b": ""} and not r.questions, (after, r.questions, r.log)


REDRAWN = """list.addEventListener('change', (e) => { if (window.again || e.target.id !== 'p2') return;
  window.again = 1;
  const row = p2.closest('.row'), fresh = row.cloneNode(true); fresh.querySelectorAll('[data-ja-id]')
  .forEach((x) => x.removeAttribute('data-ja-id')); fresh.querySelector('#l2').value = 'Spanish';
  row.replaceWith(fresh);
  document.getElementById('p2').value = ''; });"""


@pytest.mark.parametrize("rows", [TWO, _language(2, "Spanish")])
def test_a_box_drawn_again_still_takes_its_answer(srv, job_apply_home, rows):
    async def then(applier, r):
        assert _answer(srv, r, "Basic") is None
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=_page(rows, REDRAWN))
    assert after["p2"] == "Basic" and not r.questions, (after, r.questions, r.log)


def test_one_answer_for_every_row_the_card_asked_goes_in_each(srv, job_apply_home):
    async def then(applier, r):
        assert len(r.questions) == 2 and _answer(srv, r, "Basic") is None
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=_page(_language(1, "English") + _language(2, "Spanish")))
    assert (after["p1"], after["p2"]) == ("Basic", "Basic") and not r.questions, (after, r.log)


STEPS = """<!doctype html><title>Apply</title><h1 id=h></h1><form id=f onsubmit="return false"><h2>Tools</h2>
<div id=list></div><button type=button id=n>Next</button></form><div id=rows></div><script>window.pressed = [];
let s = 0;
const draw = () => { h.textContent = ['First step', 'Second step', 'Third step'][s]; list.innerHTML = s < 2
  ? '<label for=x>How many lathes were there?*</label><input id=x required>'
  : '<label for=y>What was the oldest one?*</label><input id=y required>'; };
draw(); n.onclick = () => { const box = f.querySelector('input'); if (box.value) { pressed.push(box.value); s++;
  draw(); } };</script>"""


def test_the_same_question_on_a_later_step_takes_the_answer_given_there(srv, job_apply_home):
    async def then(applier, r):
        for value in ("two", "three"):
            assert [q["label"] for q in r.questions] == ["How many lathes were there?*"], r.reason
            assert _answer(srv, r, value, "How many") is None
            await _carry_on(applier, r)
        return await r.page.evaluate("() => window.pressed")

    r, _, went = _stopped(srv, SITE, then, html=STEPS)
    assert went == ["two", "three"], (went, r.log)
    assert [q["label"] for q in r.questions] == ["What was the oldest one?*"], r.questions


def test_the_card_draws_no_box_for_what_is_theirs_in_the_browser(srv):
    from job_apply import desk as desk_module

    page_file = Path(desk_module.__file__).parent / "static" / "desk.html"
    q = {"label": "Proficiency*", "section": "Languages", "kind": "select", "options": ["Fluent"], "twin": True}
    assert placed_key(q) == "languages proficiency"

    async def draw():
        page = await srv.browser.page()
        await page.goto(page_file.as_uri())
        return await page.evaluate("""([q, theirs, after]) => [question(1, q, 0, true), question(1, theirs, 0, true),
          sheetRows([{job_id: 1, need: 'questions', status: 'needs_you', questions: [theirs]}]),
          question(1, after, 0, true)]""",
                                   [q, {**q, "in_browser": True}, {**q, "after": "Language: German"}])

    asked, theirs, sheet, after = run(draw())
    assert "Proficiency* (the one after “Language: German”)" in after and "the one after" not in asked, after
    assert "data-q" in asked and "data-q" not in theirs, theirs
    assert "Fill this in yourself in the desk's browser window." in theirs and sheet == {"rows": [], "jobs": 0}, sheet


FOLLOW_UP = _page(
    f'{_choice("a", "Have you used a lathe?", ["Yes", "No"])}<label for=x0>If yes, please explain*</label>'
    f'<input id=x0 required>{_choice("b", "Have you used a mill?", ["Yes", "No"])}',
    """list.addEventListener('change', (e) => { if (e.target.id === 'b' && !window.x1) b.insertAdjacentHTML('afterend',
    '<label for=x1>If yes, please explain*</label><input id=x1 required>'); });""", heading="<h2>Tools</h2>")


def test_a_second_follow_up_never_asked_about_is_asked_on_the_card(srv, job_apply_home):
    async def then(applier, r):
        _answer(srv, r, "Yes", "Have you")
        _answer(srv, r, "Turning shafts", "If yes")
        after = await _carry_on(applier, r)
        assert (after["x0"], after["x1"]) == ("Turning shafts", ""), (after, r.log)
        assert [(q["label"], q["after"], q.get("in_browser")) for q in r.questions] == [
            ("If yes, please explain*", "Have you used a mill: Yes", None)], (r.reason, r.questions)
        assert _answer(srv, r, "Facing plates", "If yes") is None
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=FOLLOW_UP)
    assert (after["x0"], after["x1"]) == ("Turning shafts", "Facing plates") and not r.questions, (after, r.log)


def _remembered(srv, r, value, label="Proficiency"):
    """Answered on its card with Remember as it starts, ticked."""
    sent = [{"label": _as_sent(r, q), "value": value, "remember": True} for q in r.questions
            if q["label"].startswith(label)]
    return Desk(srv)._take_answers(r, sent)


def _kept(question):
    return [a["answer"] for a in config.Profile.load().get("answers") or [] if a.get("question") == question]


@pytest.mark.parametrize("before", [True, False])
def test_an_answer_remembered_from_a_card_goes_in_the_box_it_asked_alone(srv, job_apply_home, before):
    async def then(applier, r):
        if before:
            await r.page.evaluate(GERMAN)
        assert _remembered(srv, r, "Fluent") is None and not r.once and _kept("Proficiency*") == ["Fluent"]
        after = await _carry_on(applier, r)
        if not before:
            assert after["p2"] == "Fluent" and not r.questions, (after, r.log)
            await r.page.evaluate(GERMAN)
            after = await _carry_on(applier, r)
        assert (after["p2"], after["p3"]) == ("Fluent", ""), (after, r.log)
        assert _asks_the_one_after(r, "Language: German"), (str(r.questions), r.log)
        # (nor does the desk take it for answered: on its card, on the sheet, nor by carrying on by itself)
        desk, prof = Desk(srv), config.Profile.load()
        desk.applier = applier
        assert not desk._answered(r, r.questions[0], prof, {}, kept={"proficiency"}) and desk.carry_on_answered() == []
        assert _answer(srv, r, "Basic") is None
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=_page(_language(2, "Spanish")))
    assert (after["p2"], after["p3"]) == ("Fluent", "Basic") and not r.questions, (after, r.log)
    assert _kept("Proficiency*") == ["Fluent"]


def test_a_remembered_answer_never_goes_in_a_row_drawn_as_the_card_is_filled(srv, job_apply_home):
    """The row is drawn by the card's other answer, for this application alone, which goes in first."""
    async def then(applier, r):
        assert _answer(srv, r, "Yes", "More languages") is None and _remembered(srv, r, "Fluent") is None
        return await _carry_on(applier, r)

    more = _choice("m", "More languages to add", ["Yes", "No"])
    r, _, after = _stopped(srv, SITE, then, html=_page(more + _language(2, "Spanish"), NEW_ROW))
    assert (after["p2"], after["p3"]) == ("Fluent", ""), (after, r.log)
    assert "Proficiency*" in [q["label"] for q in r.questions], r.reason


def test_a_list_the_site_sets_back_to_its_first_choice_takes_the_remembered_answer_again(srv, job_apply_home):
    """A later answer on the page made the site draw the shift list again with no blank: its "Night" stayed."""
    async def then(applier, r):
        _remembered(srv, r, "Big", "Favourite lathe")
        assert _remembered(srv, r, "Day", "Preferred shift") is None
        assert (await _carry_on(applier, r))["w"] == "Day" and [q["label"] for q in r.questions] == ["Plant*"], r.log
        _remembered(srv, r, "South", "Plant")
        return await _carry_on(applier, r)

    script = f"""list.addEventListener('change', (e) => {{
      if (e.target.id === 'q' && !window.s) list.insertAdjacentHTML('beforeend', `{_choice("s", "Plant", ["South"])}`);
      if (e.target.id === 's') w.innerHTML = '<option>Night</option><option>Day</option>'; }});"""
    html = _page(_choice("q", "Favourite lathe", ["Big", "Small"]) + _choice("w", "Preferred shift", ["Night", "Day"]),
                 script)
    r, _, after = _stopped(srv, SITE, then, html=html)
    assert after == {"q": "Big", "w": "Day", "s": "South"} and not r.questions, (after, r.log)


def test_a_row_whose_list_opens_on_a_choice_is_asked_too(srv, job_apply_home):
    """A second row's level list with no blank opened on "Fluent", and went out so with nothing said."""
    async def then(applier, r):
        assert _remembered(srv, r, "Basic") is None
        await r.page.evaluate(GERMAN.replace('<option value=""></option><option>Fluent', "<option>Fluent"))
        after = await _carry_on(applier, r)
        assert (after["p2"], after["p3"]) == ("Basic", "Fluent"), (after, r.log)
        assert _asks_the_one_after(r, "Language: German"), (str(r.questions), r.log)
        assert _answer(srv, r, level) is None
        return await _carry_on(applier, r)

    for level in ("Basic", "Fluent"):
        r, _, after = _stopped(srv, SITE + f"/{level}", then, html=_page(_language(2, "Spanish")))
        assert (after["p2"], after["p3"]) == ("Basic", level) and not r.questions, (after, r.log)
        (config.home() / "answers.yaml").unlink()


def test_a_card_never_names_the_row_before_where_rows_begin_with_the_box_it_asks(srv, job_apply_home):
    def row(i, language, level=""):
        return (f'<div class=row>{_choice(f"p{i}", "Proficiency", ["Fluent", "Basic"], level)}'
                f'{_choice(f"l{i}", "Language", ["Spanish", "German"], language)}</div>')

    r, _, _ = _stopped(srv, SITE, html=_page(row(2, "Spanish", "Fluent") + row(3, "German")))
    assert [(q["label"], q.get("after") or "") for q in r.questions] == [("Proficiency*", "")], r.questions


def test_an_optional_box_left_since_the_answer_was_for_another_says_so(srv, job_apply_home):
    async def then(applier, r):
        assert _remembered(srv, r, "Fluent") is None
        await r.page.evaluate(GERMAN.replace("Proficiency*", "Proficiency").replace("id=p3 required", "id=p3"))
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=_page(_language(2, "Spanish")))
    assert after["p3"] == "" and not r.questions, (after, r.questions)
    assert "your answer was for another box with the same words" in str(r.went_in.left), r.went_in.left


def test_the_sheet_keeps_what_was_typed_for_its_own_row(srv):
    from job_apply import desk as desk_module

    page_file = Path(desk_module.__file__).parent / "static" / "desk.html"
    q = {"label": "Proficiency*", "section": "Languages", "kind": "select", "options": ["Fluent"], "twin": True}

    async def keys():
        page = await srv.browser.page()
        await page.goto(page_file.as_uri())
        return await page.evaluate("""([q]) => ['German', 'French'].map((l) => sheetRows([{job_id: 1, need: 'questions',
          status: 'needs_you', questions: [{...q, after: `Language: ${l}`}]}]).rows[0].key)""", [q])

    german, french = run(keys())
    assert german != french


def test_a_remembered_answer_still_goes_in_a_box_alone_with_its_words(srv, job_apply_home):
    """On a page loaded again, on a later step, and after the desk was restarted."""
    async def then(applier, r):
        assert _remembered(srv, r, "two", "How many") is None
        await r.page.reload()
        await _carry_on(applier, r)
        return await r.page.evaluate("() => window.pressed")

    r, _, went = _stopped(srv, SITE, then, html=STEPS)
    assert went == ["two", "two"] and [q["label"] for q in r.questions] == ["What was the oldest one?*"], (went, r.log)


def test_after_a_restart_one_of_several_is_asked_still(srv, job_apply_home):
    async def then(applier, r):
        assert _remembered(srv, r, "Fluent") is None
        again = pipeline.Run(job_id=r.job_id, title=r.title, company=r.company)
        pipeline._restore_asked_once(srv, again)
        assert again.remembered == {"proficiency": set()} and "fluent" not in str(again.public()).lower()
        r.remembered = again.remembered  # (the desk started anew: what it kept in the job's folder is all it has)
        alone = await _carry_on(applier, r)
        assert alone["p2"] == "Fluent" and not r.questions, (alone, r.log)
        await r.page.evaluate(GERMAN)
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=_page(_language(2, "Spanish")))
    assert (after["p2"], after["p3"]) == ("Fluent", "") and _asks_the_one_after(r, "Language: German"), (after, r.log)


def test_an_answer_kept_before_this_application_goes_in_each_as_ever(srv, job_apply_home):
    config.save_answer("Proficiency*", "Fluent", "Another Employer")

    async def then(applier, r):
        return await r.page.evaluate(ALL)

    r, _, after = _stopped(srv, SITE, then, html=_page(_language(1, "English") + _language(2, "Spanish")))
    assert (after["p1"], after["p2"]) == ("Fluent", "Fluent") and not r.questions, (after, r.log)


def _ticks(i, kind, chosen=""):
    return f'<fieldset class=row id=g{i}><legend>Do you like it?*</legend>' + "".join(
        f'<label><input type={kind} name=n{i} value="{v}" required{" checked" if v == chosen else ""}>{v}</label>'
        for v in ("Yes", "No")) + "</fieldset>"


def test_a_remembered_choice_goes_in_the_group_the_card_asked_alone(srv, job_apply_home):
    async def then(applier, r):
        assert _remembered(srv, r, "Yes", "Do you like") is None
        await r.page.evaluate(f"() => list.insertAdjacentHTML('beforeend', `{_ticks(2, 'radio')}`)")
        await _carry_on(applier, r)
        return await r.page.evaluate("() => [...document.querySelectorAll(':checked')].map((x) => x.name + x.value)")

    r, _, chosen = _stopped(srv, SITE, then, html=_page(_ticks(1, "radio")))
    assert chosen == ["n1Yes"] and [q["label"] for q in r.questions] == ["Do you like it?*"], (chosen, r.log)


def test_an_answer_never_goes_in_a_box_drawn_since_under_another_persons_heading(srv, job_apply_home):
    def under(heading, i):
        return (f'<fieldset><legend>{heading}</legend><label for={i}>Most used lathe*</label>'
                f'<input id={i} required></fieldset>')

    async def then(applier, r):
        await r.page.evaluate(f"() => {{ list.innerHTML = `{under('Reference', 'b')}`; }}")
        assert _answer(srv, r, "My lathe", "Most used") is None
        after = await _carry_on(applier, r)
        assert after["b"] == "" and [(q["section"], q.get("in_browser")) for q in r.questions] == [
            ("Reference", None)], (after, r.questions, r.log)
        # (asked there, and drawn again there: theirs, and it goes in)
        await r.page.evaluate(f"() => {{ list.innerHTML = `{under('Reference', 'c')}`; }}")
        assert _answer(srv, r, "Their lathe", "Most used") is None
        return await _carry_on(applier, r)

    r, _, after = _stopped(srv, SITE, then, html=_page(under("Applicant tools", "a"), heading=""))
    assert after["c"] == "Their lathe" and not r.questions, (after, r.log)


def test_an_id_typed_on_a_card_stays_out_of_reports_once_a_later_step_asks_again(srv, job_apply_home):
    steps = STEPS.replace("How many lathes were there?", "Passport number")

    async def then(applier, r):
        assert "one application" not in (_answer(srv, r, "X1234567", "Passport") or "")
        await _carry_on(applier, r)
        assert [q["label"] for q in r.questions] == ["Passport number*"] and not r.once, (r.reason, r.once)
        for hidden in (applier._report_hidden(r), applier._history_hidden(r)):
            assert "X1234567" in hidden
        assert "X1234567" not in str(r.public())
        # (and one typed wrong, answered again)
        _answer(srv, r, "Y7654321", "Passport")
        _answer(srv, r, "Z7654321", "Passport")
        assert {"X1234567", "Y7654321", "Z7654321"} <= applier._report_hidden(r)

    _stopped(srv, SITE, then, html=steps)

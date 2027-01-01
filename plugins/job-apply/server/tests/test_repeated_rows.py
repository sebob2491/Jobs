"""Boxes of a form that say the same words (a skills table's "Type*" in every row) each keep their own answer: the
key holds the row's own words, never its place, and two answers that would still meet at one key are refused.
Made-up pages only: the repo is public."""

import pytest
from conftest import browser_available, fixture_url, run

import job_apply.pipeline as pipeline
from job_apply.desk import Desk
from job_apply.pipeline import Applier, Run, placed_key, question_key

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


def _read(srv):
    return run(srv.inspect_form(include_dropdown_options=False))


def _boxes(data, label):
    return [f for f in data["fields"] if f["label"] == label]


def _key(q):
    """What the card sends for a repeated box (desk.html's question())."""
    row = f" | {q.get('row_text') or ''}" if q.get("twin") else ""
    return f"{q.get('section') or ''} | {q['label']} | {q.get('sublabel') or ''}{row}"


def _stopped(data, *labels):
    r = Run(1, "Technician", "Example Gas")
    r.status, r.need = "needs_you", "questions"
    r.questions = [pipeline.asked_with(f, pipeline._QUESTION_KEYS)
                   for label in labels for f in _boxes(data, label)]
    return r


def test_each_row_keeps_its_own_answer(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "ONCE_SETTLE", 0)
    run(srv.open_application(url=fixture_url("site/skills-rows.html")))
    data = _read(srv)
    types = _boxes(data, "Type*")
    assert [f.get("row_text") for f in types] == ["Matlab", "Soldering", "Forklift"], types
    assert len({placed_key(f) for f in types}) == 3
    # (a question asked once keeps the key it had: remembered answers still match)
    one = _boxes(data, "Preferred shift*")[0]
    assert "twin" not in one and placed_key(one) == question_key("| Preferred shift* |")

    desk = Desk(srv)
    r = _stopped(data, "Type*")
    picks = ["Skill - Advanced", "Skill - Beginner", "Certification / License"]
    desk._take_answers(r, [{"label": _key(q), "value": v} for q, v in zip(r.questions, picks)])
    applier = Applier(srv)

    async def look(**kw):
        return await srv.inspect_form(include_dropdown_options=False), ""

    applier._look = look
    assert run(applier._fill_once(r, data)) == {}
    assert [f["value"] for f in _boxes(_read(srv), "Type*")] == picks


def test_an_answer_by_the_bare_label_goes_in_no_row(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "ONCE_SETTLE", 0)
    run(srv.open_application(url=fixture_url("site/skills-rows.html")))
    data = _read(srv)
    applier = Applier(srv)
    r = Run(1, "Technician", "Example Gas")
    r.once[question_key("Type*")] = "Skill - Advanced"
    assert run(applier._fill_once(r, data)) == {}
    assert [f["value"] for f in _boxes(_read(srv), "Type*")] == ["", "", ""]


def test_two_answers_that_meet_at_one_key_are_refused(srv):
    run(srv.open_application(url=fixture_url("site/skills-rows.html")))
    data = _read(srv)
    levels = _boxes(data, "Level*")
    assert [f.get("row_text") for f in levels] == [None, None] and placed_key(levels[0]) == placed_key(levels[1])
    desk = Desk(srv)
    for values in (["Fluent", "Basic"], ["Fluent"]):  # (two different ones, and one for one of them)
        r = _stopped(data, "Level*")
        with pytest.raises(ValueError, match="can't tell those rows apart"):
            desk._take_answers(r, [{"label": _key(q), "value": v} for q, v in zip(r.questions, values)])
        assert not r.once
    r = _stopped(data, "Level*")
    desk._take_answers(r, [{"label": _key(q), "value": "Basic"} for q in r.questions])
    assert r.once == {placed_key(levels[0]): "Basic"}


def test_the_card_names_the_row_and_sends_its_key(srv):
    from job_apply import desk as desk_module

    run(srv.open_application(url=fixture_url("site/skills-rows.html")))
    types = [pipeline.asked_with(f, pipeline._QUESTION_KEYS) for f in _boxes(_read(srv), "Type*")]
    page_file = desk_module.Path(desk_module.__file__).parent / "static" / "desk.html"

    async def draw():
        page = await srv.browser.page()
        await page.goto(page_file.as_uri())
        return await page.evaluate("(qs) => qs.map((q, i) => question(1, q, i, true, 'Example Gas'))", types)

    html = run(draw())
    for q, drawn in zip(types, html):
        assert f"your level at “{q['row_text']}”" in drawn, drawn  # (a skills table's row is its skill)
        assert f'data-q=" | Type* |  | {q["row_text"]}"' in drawn and "data-remember" not in drawn, drawn


SECURITY = """<!doctype html><html><body><h1>Create Account</h1><form><h2>Security questions</h2>
<div><p>First question</p><label for="q1">Security Question*</label><select id="q1" required><option value=""></option>
<option>Pet?</option></select><label for="a1">Answer*</label><input id="a1" required value="SAMPLE-ONE"></div>
<div><p>Second question</p><label for="q2">Security Question*</label><select id="q2" required><option value=""></option>
<option>City?</option></select><label for="a2">Answer*</label><input id="a2" required></div></form></body></html>"""


def test_two_alike_security_questions_stay_in_the_browser_and_no_answer_names_a_row(srv, tmp_path):
    """The review of 0.4.93: a card of them could never be answered, and an answer typed there became its question's
    row words."""
    (tmp_path / "s.html").write_text(SECURITY, encoding="utf-8")
    run(srv.open_application(url=(tmp_path / "s.html").as_uri()))
    data = _read(srv)
    assert not any("SAMPLE" in str(f.get("row_text")) for f in data["fields"])
    assert pipeline._account_card_boxes(data["fields"], ["Security questions"]) == []


@pytest.mark.parametrize("first", ["Skill", "Skill Code", "Response area"])
def test_a_rows_words_come_from_any_box_that_holds_no_secret(srv, tmp_path, first):
    rows = "".join(f'<div><label for="s{n}">{first}*</label><input id="s{n}" required value="{word}">'
                   f'<label for="t{n}">Type*</label><select id="t{n}" required><option value=""></option>'
                   "<option>A</option></select></div>" for n, word in enumerate(("Welding", "Forklift")))
    (tmp_path / "r.html").write_text(f"<!doctype html><html><body><h1>Skills</h1><form>{rows}</form></body></html>",
                                     encoding="utf-8")
    run(srv.open_application(url=(tmp_path / "r.html").as_uri()))
    said = [str(f.get("row_text")) for f in _boxes(_read(srv), "Type*")]
    assert "Welding" in said[0] and "Forklift" in said[1], said


@pytest.mark.parametrize("box", ["Response", "Your response", "Hint", "Passcode", "Mother's maiden name"])
def test_what_is_typed_beside_a_security_question_never_names_its_row(srv, tmp_path, box):
    rows = "".join(f'<div><label for="q{n}">Security Question*</label><select id="q{n}" required>'
                   f'<option value=""></option><option>Pet?</option></select><label for="a{n}">{box}*</label>'
                   f'<input id="a{n}" required value="{word}"></div>'
                   for n, word in enumerate(("SAMPLE-A", "SAMPLE-B")))
    (tmp_path / "s.html").write_text(f"<!doctype html><html><body><h1>Account</h1><form>{rows}</form></body></html>",
                                     encoding="utf-8")
    run(srv.open_application(url=(tmp_path / "s.html").as_uri()))
    fields = _read(srv)["fields"]
    assert len(fields) == 4 and not any("SAMPLE" in str(f.get("row_text")) for f in fields), fields

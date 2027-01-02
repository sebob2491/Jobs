"""A "select all that apply" question was a list taking one on its card, and an answer the box didn't take showed as
"(ValueError: ... doesn't match any option: [...])". It takes several ticks,
all go in, and no card shows an error raw."""

import json

import pytest

from conftest import browser_available, fixture_url, run
from test_desk_similar_page import _card, _stops_state
from test_look_over import quick, state, until  # noqa: F401 (a fixture)

from job_apply.desk import Desk
from job_apply.pipeline import Run

SHIFTS = "Which shifts can you work? Select all that apply"


def test_several_ticked_on_the_card_all_go_in(srv):
    job = srv.add_job(url=fixture_url("site/several-ticks.html"), title="Technician", company="Example Fab")["job"]
    desk = Desk(srv)
    applier = desk.applier

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            asked = {q["label"].rstrip(" *"): q for q in r.public()["questions"]}
            answers = [{"label": q["label"], "remember": False,
                        "value": ["Days", "Nights"] if "shifts" in name else ["Lathe", "Press brake"]}
                       for name, q in asked.items()]
            desk.answer(r.job_id, answers)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return asked, r, await r.page.evaluate(
                "[[...document.querySelectorAll('[name=shift]:checked')].map(b => b.value), "
                "[...document.getElementById('tools').selectedOptions].map(o => o.text)]")
        finally:
            await applier.stop()

    asked, r, went = run(go())
    assert len(asked) == 2, asked
    assert went == [["Days", "Nights"], ["Lathe", "Press brake"]], (r.reason, r.log)
    assert r.status == "ready", (r.reason, r.log)


def test_a_cards_error_is_said_in_plain_words():
    r = Run(job_id=1, title="Technician", company="Example Fab", status="needs_you")
    r.questions = [{"label": "Shift", "kind": "text", "error": "ValueError: ['Graveyard', 'Split'] doesn't match any "
                    "option: ['Days', 'Nights']"},
                   {"label": "Start", "kind": "text", "error": "TimeoutError: the box went away"}]
    first, second = r.public()["questions"]
    assert first["error"] == "the site's list has no \u201cGraveyard, Split\u201d: pick from its choices", first
    assert first["options"] == ["Days", "Nights"]
    assert second["error"] == "the box went away"


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_card_takes_several_ticks_and_sends_them_as_a_list(srv, job_apply_home, monkeypatch):
    data = _stops_state(similar=False)
    q = next(r["run"] for r in data["listings"] if r.get("run") and r["run"]["job_id"] == 1)["questions"][1]
    q.update(label=SHIFTS, kind="checkbox_group", options=["Days", "Swings", "Nights"])
    form = 'form[data-answer="1"]'

    async def go():
        async with _card(srv, monkeypatch, data) as (page, calls):
            await page.check(f'{form} [data-tick][value="Days"]')
            await page.check(f'{form} [data-tick][value="Nights"]')
            async with page.expect_response("**/api/answer"):
                await page.click('[data-job="1"][data-job-act="save"]')
            return calls["answered"]

    sent = run(go())
    mine = [a for a in sent[0]["answers"] if a["label"].startswith("Which shifts")]
    assert [(a["value"], a["remember"]) for a in mine] == [(["Days", "Nights"], False)], json.dumps(sent)

"""Your details to copy: a card stopped on a bot check or CAPTCHA, or turned away by the site (try_later, site_blocks),
offers the person's details and that application's answers as rows to copy, for applying in their own browser. The
route behind it (GET /api/handoff/<job>), and the panel on the page. Made-up people, employers and numbers only."""

import json
from datetime import date

import pytest
import yaml
from conftest import browser_available, run
from test_desk import _client
from test_desk_home import _canned_desk, _on_canned_page
from test_desk_next import _desk_state

from job_apply.desk import Desk
from job_apply.pipeline import Run

SCHOOL_ONLY = "Example Community College"
PASSWORD = "Zq9-example-site-password"


def _answer(page: str, label: str, value: str, section: str = "") -> dict:
    return {"page": page, "section": section, "label": label, "value": value, "kind": "answer"}


def _with_runs(desk: Desk, *rows: tuple[int, str, str]) -> Desk:
    """Runs for the job ids given (id, status, code) with the answers that went in, planted ones included."""
    for job_id, status, code in rows:
        r = Run(job_id, "Technician", f"Example Fab {job_id}", status=status, reason="Waiting.")
        r.code = code
        for i, (label, value) in enumerate([("Are you able to lift 50 pounds?", "Yes"),
                                             ("Social Security Number", "000-00-0000"), ("Password", PASSWORD),
                                             ("Create a password", PASSWORD), ("Enter the verification code", "123456"),
                                             ("Security question 1 answer", "Rex"),
                                             ("Preferred start", "<b>x</b>")]):
            r.went_in.put(f"k{i}", _answer("Questions", label, value))
        desk.applier.runs[job_id] = r
    return desk


def _calls(desk: Desk, asks: list[str], token: bool = True) -> list[tuple[int, dict]]:
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with _client(desk) as c:
                out = []
                for path in asks:
                    got = await c.get(path, headers={"x-desk-token": desk.token} if token else {})
                    out.append((got.status_code, got.json()))
                return out
        finally:
            await desk.stop()
    return run(go())


def _desk(srv) -> Desk:
    desk = Desk(srv)
    desk.applier.start = lambda: None
    return desk


def _coursework_profile(home) -> None:
    path = home / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["education_history"].append({"school": SCHOOL_ONLY, "degree": "", "start": 2014, "end": 2015})
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")


def test_the_route_gives_the_profiles_details_jobs_schools_and_the_applications_answers(srv, job_apply_home):
    _coursework_profile(job_apply_home)
    desk = _with_runs(_desk(srv), (7, "needs_you", "bot_check"))
    (status, body), = _calls(desk, ["/api/handoff/7"])
    assert status == 200
    groups = {g["name"]: g["rows"] for g in body["groups"]}
    assert list(groups) == ["You", "Work history", "Education", "This application's answers"]
    you = {r["label"]: r["value"] for r in groups["You"]}
    assert you["Full name"] == "Sam Rivera" and you["Email"] == "sam.rivera@example.com"
    assert you["Phone"] == "480-555-0123" and you["Street address"] == "100 W Main St"
    assert (you["City"], you["State"], you["Zip"]) == ("Chandler", "AZ", "85225")
    assert groups["Work history"][0] == {"label": "Equipment Technician at Intel",
                                         "value": "2021-03 – present, Chandler, AZ"}
    assert groups["Work history"][1]["value"] == "Jun 2018 – 02/2021, Tempe, AZ"
    assert groups["Education"][0] == {"label": "Arizona State University",
                                      "value": "BS Electrical Engineering"}
    assert groups["Education"][1] == {"label": SCHOOL_ONLY, "value": ""}
    answers = [(r["label"], r["value"]) for r in groups["This application's answers"]]
    assert answers == [("Are you able to lift 50 pounds?", "Yes"), ("Preferred start", "<b>x</b>")]
    assert body["resume"] == {"name": "", "day": date.today().isoformat(), "how": "added"}
    said = json.dumps(body)
    for never in (PASSWORD, "000-00-0000", "123456", "Rex", str(job_apply_home)):
        assert never not in said


def test_a_planted_identity_number_or_password_never_leaves_even_with_a_new_label(srv, job_apply_home):
    desk = _with_runs(_desk(srv), (8, "needs_you", "captcha"))
    desk.applier.runs[8].went_in.put("z", _answer("Questions", "Passport number", "X0000000"))
    desk.applier.runs[8].went_in.put("y", _answer("Questions", "Secret question answer", "Rex2"))
    (_, body), = _calls(desk, ["/api/handoff/8"])
    said = json.dumps(body)
    assert "X0000000" not in said and "Rex2" not in said


def test_an_unknown_job_is_a_404_and_the_page_key_is_needed(srv, job_apply_home):
    desk = _with_runs(_desk(srv), (7, "needs_you", "bot_check"))
    got = _calls(desk, ["/api/handoff/99", "/api/handoff/99999999999999999999999"])
    assert [s for s, _ in got] == [404, 404] and all("error" in b for _, b in got)
    assert [s for s, _ in _calls(_with_runs(_desk(srv), (7, "needs_you", "bot_check")), ["/api/handoff/7"],
                                 token=False)] == [403]


def test_the_polled_state_holds_none_of_the_details_the_panel_fetches(srv, job_apply_home):
    desk = _with_runs(_desk(srv), (7, "needs_you", "bot_check"))
    (status, state), = _calls(desk, ["/api/state"])
    said = json.dumps(state)
    assert status == 200 and "sam.rivera@example.com" not in said and "480-555-0123" not in said
    assert "100 W Main St" not in said


# ---------------------------------------------------------------------------- the page

pytestmark_page = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
HANDOFF = "details.handoff[data-handoff]"
CARD_TEXT = "Your details to copy"


def _page_desk(srv, monkeypatch):
    state = _desk_state([{"status": "needs_you", "need": "bot_check", "code": "bot_check", "reason": "A check."},
                         {"status": "needs_you", "need": "stuck", "code": "try_later", "reason": "Turned away."},
                         {"status": "needs_you", "need": "questions", "code": "questions", "reason": "Asks."}])
    for row in state["listings"]:  # (job ids 100, 101, 102)
        row["url"] = f"https://careers.example.com/{row['job_id']}"
    desk = _canned_desk(srv, monkeypatch, state)
    _with_runs(desk, (100, "needs_you", "bot_check"), (101, "needs_you", "try_later"), (102, "needs_you", "questions"))
    return desk


@pytestmark_page
def test_the_check_and_turned_away_cards_show_a_closed_panel_and_no_other_card_does(srv, job_apply_home, monkeypatch):
    desk = _page_desk(srv, monkeypatch)

    async def read(page):
        await page.wait_for_selector("[data-task]", state="attached")
        return await page.evaluate("""() => [...document.querySelectorAll('[data-task]')].map((t) => ({
          id: t.dataset.task, line: t.querySelector('[data-own-browser]')?.innerText || '',
          panel: [...t.querySelectorAll('details.handoff')].map((d) => [d.open, d.innerText.trim(),
            d.previousElementSibling === t.querySelector('[data-own-browser]')])}))""")

    got = {c["id"]: c for c in _on_canned_page(desk, "home", read)}
    assert "your own browser" in got["100"]["line"] and got["100"]["line"].startswith("If the check keeps")
    assert got["101"]["line"].startswith("If the site keeps turning the desk away, apply in your own browser")
    assert got["100"]["panel"] == [[False, CARD_TEXT, True]] == got["101"]["panel"]
    assert got["102"]["line"] == "" and got["102"]["panel"] == []


@pytestmark_page
def test_opening_the_panel_draws_the_groups_as_text_and_copy_puts_a_value_on_the_clipboard(srv, job_apply_home,
                                                                                         monkeypatch):
    desk = _page_desk(srv, monkeypatch)

    async def body(page):
        await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        await page.wait_for_selector("[data-task]", state="attached")
        await page.evaluate("() => { const d = document.querySelector('[data-task=\"100\"] details.handoff');"
                            " d.closest('[data-body]').scrollIntoView(); d.open = true; }")
        await page.wait_for_selector("[data-task=\"100\"] .handoff-body dl")
        drawn = await page.evaluate("""() => { const b = document.querySelector('[data-task="100"] .handoff-body');
          return {heads: [...b.querySelectorAll('h4')].map((h) => h.textContent), text: b.innerText,
                  elements: b.querySelectorAll('b').length}; }""")
        mail = page.locator('[data-task="100"] .handoff-body dt:text-is("Email") + dd button')
        await mail.evaluate("(b) => b.click()")
        await page.wait_for_function("(b) => b.textContent === 'Copied'", arg=await mail.element_handle())
        return drawn, await page.evaluate("() => navigator.clipboard.readText()")

    drawn, clip = _on_canned_page(desk, "home", body)
    assert drawn["heads"] == ["You", "Work history", "Education", "This application's answers"]
    assert "<b>x</b>" in drawn["text"] and drawn["elements"] == 0 and "Your resume: added " in drawn["text"]
    assert clip == "sam.rivera@example.com"


@pytestmark_page
def test_a_panel_the_desk_cant_answer_says_so(srv, job_apply_home, monkeypatch):
    desk = _page_desk(srv, monkeypatch)
    desk.applier.runs.pop(100)  # (the desk's runs no longer hold the card's job)

    async def body(page):
        await page.wait_for_selector("[data-task]", state="attached")
        await page.evaluate("() => { document.querySelector('[data-task=\"100\"] details.handoff').open = true; }")
        await page.wait_for_selector("[data-task=\"100\"] .handoff-body")
        return await page.inner_text("[data-task=\"100\"] .handoff-body")

    assert "Couldn't load your details." in _on_canned_page(desk, "home", body)

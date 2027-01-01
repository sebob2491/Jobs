"""One main button per card, the rest under More (the design of Dec 2026, C3). The page is drawn from the canned states
of tests/fixtures/desk (made-up values only), every card opened, and read as a person would: what each card's controls
are, that none is lost, that the More menu works from the keyboard, and what Save and carry on and Submit send."""

import contextlib
import copy
import json
import re

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk_cards import DESK_FIXTURES

from job_apply.desk import Desk
from job_apply.pipeline import RESTART_BEGUN, RESTART_CHECK

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

_OPEN_ALL = """() => document.querySelectorAll('[data-open][aria-expanded=false]').forEach((b) => b.click())"""


@contextlib.asynccontextmanager
async def _page(srv, monkeypatch, state_name: str, answers: list | None = None, dialogs: list | None = None,
                edit=None, on_post=None):
    """The desk's page drawn from a saved state, every card opened; with the calls made to /api (besides the refresh)
    answered {"ok": true}, and the dialogs shown (dismissed, or accepted when `answers` is [True]). `edit(state)`
    changes the state before the page opens; `on_post(path, state)` after each call, as the desk would (the next
    refresh draws it)."""
    state = copy.deepcopy(json.loads((DESK_FIXTURES / state_name).read_text(encoding="utf-8")))
    if edit is not None:
        edit(state)
    monkeypatch.setattr(Desk, "state", lambda self: copy.deepcopy(state))
    desk = Desk(srv)
    desk.applier.start = lambda: None
    calls: list[tuple[str, object]] = []

    async def fake(route):
        url = route.request.url.split("/api/", 1)[1].split("?", 1)[0]
        if url in ("state", "seen") or route.request.method != "POST":
            await route.continue_()
            return
        body = route.request.post_data
        calls.append((url, json.loads(body) if body else None))
        if on_post is not None:
            on_post(url, state)
        await route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    await desk.start(port=0, open_browser=False)
    try:
        async with person_browser() as browser:
            page = await browser.new_page(viewport={"width": 1280, "height": 1400})
            await page.route("**/api/**", fake)

            async def on_dialog(d):
                if dialogs is not None:
                    dialogs.append(d.message)
                await (d.accept() if answers == [True] else d.dismiss())

            page.on("dialog", on_dialog)
            await open_desk(page, desk)
            await page.wait_for_selector("#plugin-version:not(:empty)")
            # (Show N more pressed: every card)
            await page.evaluate("() => document.getElementById('needs-more').click()")
            await page.evaluate(_OPEN_ALL)
            await page.wait_for_timeout(100)
            yield page, calls
            await browser.close()
    finally:
        await desk.stop()


async def _controls(page) -> dict[str, list]:
    """Each card's controls by `employer#n`: [text, act, where (row, body or more), primary], in the page's order."""
    return await page.evaluate("""() => {
      const out = {}, seen = {};
      for (const t of document.querySelectorAll('.task[data-task]')) {
        const who = t.querySelector('h3 .small').innerText.replace('· ', '').trim();
        const key = `${who}#${seen[who] = (seen[who] ?? -1) + 1}`;
        out[key] = [...t.querySelectorAll('button[data-job-act], a[role=menuitem], a.button')].map((b) => [
          b.innerText.trim(), b.dataset.jobAct || 'link',
          b.closest('.more') ? 'more' : b.closest('.trow') ? 'row' : 'body', b.classList.contains('primary')]);
      }
      return out;
    }""")


def _main(controls: list) -> list[str]:
    return [c[0] for c in controls if c[3] and c[2] != "more"]


# the acts (row, body and More together) each card draws, by employer: what the card's list held before, less the
# Carry on a questions card's Save and carry on now is, with Cover letter and Report a problem as before
_STOPS = {
    "Example Questions#0": {"save", "show", "skip", "applied", "report"},
    "Example Sign In#0": {"show", "resume", "later", "skip", "applied", "report"},
    "Example Code#0": {"show", "resume", "skip", "applied", "report"},
    "Example Bot#0": {"show", "resume", "skip", "applied", "report"},
    "Example Captcha#0": {"show", "submit", "applied", "skip", "report"},
    "Example Stuck#0": {"show", "resume", "skip", "applied", "report"},
    "Example Site Error#0": {"show", "resume", "retry", "skip", "applied", "report"},
    "Example Refusing#0": {"report", "applied", "skip", "retry"},
    "Example Not Sent#0": {"show", "submit", "applied", "skip", "report"},
    "Example Own Submit#0": {"show", "applied", "skip", "report"},
    "Example Check#0": {"show", "applied", "skip", "report"},
    "Example Tailor#0": {"usual_resume", "skip", "report"},
    "Example Twice#0": {"apply_anyway", "skip", "report"},
    "Example Restart#0": {"resume", "skip", "applied", "report"},
    "Example Letter#0": {"letter_ok", "letters_off", "skip", "report"},
    "Example Looks Sent#0": {"applied", "resume", "show", "skip", "report"},
    "Example Watching#0": {"show", "resume", "skip", "applied", "report"},
}
_READY = {
    "Example Ready#0": {"show", "submit", "skip", "applied", "letter", "report"},
    "Example Failed#0": {"resume", "show", "skip", "applied", "report"},
    "Example Sent#0": {"report"},
    "Example Skipped#0": {"unskip", "report"},
}


def test_each_card_has_one_main_button(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            stops = await _controls(page)
        async with _page(srv, monkeypatch, "state-ready.json") as (page, _):
            ready = await _controls(page)
        return stops, ready

    stops, ready = run(go())
    for name, controls in {**stops, **ready}.items():
        outside = [c for c in controls if c[2] != "more"]
        assert len([c for c in outside if c[3] and c[1] != "link"]) <= 1, (name, controls)
        # (at most two buttons in view: the card's main one and its next. Only Submit has the main colour)
        if name != "Example Refusing#0":
            assert len([c for c in outside if c[1] not in ("report", "letter")]) <= 2, (name, controls)
        assert all(c[1] == "submit" for c in controls if c[3]), (name, controls)
    mains = {name.split("#")[0]: _main(c) for name, c in {**stops, **ready}.items()}
    assert mains["Example Captcha"] == ["Submit"] and mains["Example Ready"] == ["Submit"], mains
    # (what was the card's main button is still there in view, plain: in its row or beside it, never under More)
    for who, label in (("Example Questions", "Save and carry on"), ("Example Sign In", "Show in browser"),
                       ("Example Failed", "Try again"), ("Example Letter", "Use it"), ("Example Site Error", "Try now"),
                       ("Example Looks Sent", "Looks sent: mark as applied")):
        card = {c[0]: c for c in {**stops, **ready}[who + "#0"]}
        assert card[label][2] != "more", (who, card)
    # (a watched stop whose tab came to say it went in: the person's own press marking it applied, and the Carry on its
    # words name for "if not", are in view)
    looks_sent = {c[0]: c for c in stops["Example Looks Sent#0"]}
    assert looks_sent["Looks sent: mark as applied"][1] == "applied", looks_sent
    assert looks_sent["Carry on"][2] != "more", looks_sent
    # (the last card of a site that kept refusing: all its five ways out in view, in their order, none under More)
    refusing = stops["Example Refusing#0"]
    assert [c[0] for c in refusing] == ["Report a problem", "Open the posting", "I submitted it myself", "Skip job",
                                        "Try again"], refusing
    assert all(c[2] != "more" for c in refusing), refusing


def test_more_holds_the_rest_and_nothing_is_lost(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            stops = await _controls(page)
        async with _page(srv, monkeypatch, "state-ready.json") as (page, _):
            ready = await _controls(page)
        return stops, ready

    stops, ready = run(go())
    for seen, want in ((stops, _STOPS), (ready, _READY)):
        for name, acts in want.items():
            got = {c[1] for c in seen[name]}
            assert got - {"link"} == acts, (name, sorted(got), sorted(acts), seen[name])
    # (the More menu holds the rest: Skip job and Report a problem are under it on the Questions card, not beside it)
    questions = stops["Example Questions#0"]
    assert [c[0] for c in questions if c[2] == "more"] == ["Skip job", "I submitted it myself",
                                                          "Report a problem"], questions
    assert [c[0] for c in questions if c[2] != "more"] == ["Save and carry on", "Show in browser"], questions
    assert "Fill these in" not in [c[0] for c in questions] and "Carry on" not in [c[0] for c in questions]


def test_more_menu_works_from_the_keyboard(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            task = page.locator('.task:has(h3:has-text("Example Stuck"))')
            more = task.locator("[data-more-button]")
            panel = task.locator('[role="menu"]')
            assert await panel.get_attribute("aria-labelledby") == await more.get_attribute("id")
            assert await more.get_attribute("aria-haspopup") == "menu" and await panel.is_hidden()
            focused = "() => document.activeElement.dataset.moreItem || document.activeElement.dataset.moreButton || ''"
            items = [await i.get_attribute("data-more-item") for i in await task.locator('[role="menuitem"]').all()]
            assert items == ["skip", "already", "report"], items
            await more.focus()
            await page.keyboard.press("Enter")
            assert await more.get_attribute("aria-expanded") == "true" and await panel.is_visible()
            assert await page.evaluate(focused) == items[0]
            await page.keyboard.press("ArrowDown")
            assert await page.evaluate(focused) == items[1]
            await page.keyboard.press("ArrowUp")
            assert await page.evaluate(focused) == items[0]
            await page.keyboard.press("End")
            assert await page.evaluate(focused) == items[-1]
            await page.keyboard.press("ArrowDown")  # (wraps)
            assert await page.evaluate(focused) == items[0]
            await page.keyboard.press("Home")
            assert await page.evaluate(focused) == items[0]
            # an open menu survives the page's refreshes, with the keyboard still in it
            await page.wait_for_timeout(3500)
            assert await more.get_attribute("aria-expanded") == "true" and await panel.is_visible()
            assert await page.evaluate("() => !!document.activeElement.closest('.more [role=menu]')")
            await page.keyboard.press("Escape")
            assert await panel.is_hidden() and await more.get_attribute("aria-expanded") == "false"
            assert await page.evaluate("() => document.activeElement.dataset.moreButton !== undefined")
            await page.keyboard.press("ArrowUp")
            assert await panel.is_visible() and await page.evaluate(focused) == items[-1]
            await page.keyboard.press("Tab")
            assert await panel.is_hidden()
            await more.click()
            assert await panel.is_visible()
            await page.mouse.click(5, 5)
            assert await panel.is_hidden()
            await more.focus()
            await page.keyboard.press("Space")
            assert await panel.is_visible()

    run(go())


def test_save_and_carry_on_answers_or_carries_on(srv, job_apply_home, monkeypatch):
    dialogs: list[str] = []

    async def go():
        out = []
        async with _page(srv, monkeypatch, "state-stops.json", dialogs=dialogs) as (page, calls):
            task = page.locator('.task:has(h3:has-text("Example Questions"))')
            job = await task.get_attribute("data-task")
            save = task.locator("[data-job-act=save]")
            await task.locator('select[data-q="Do you have a valid driver\'s license?"]').select_option("Yes")
            await save.click()
            await page.wait_for_timeout(300)
            out.append(list(calls))
            calls.clear()
            await task.locator('select[data-q="Do you have a valid driver\'s license?"]').select_option("")
            await save.click()
            await page.wait_for_timeout(300)
            out.append(list(calls))
            calls.clear()
            await task.locator('[data-remember="Employee ID (if previously employed)"]').check()
            await save.click()
            await page.wait_for_timeout(300)
            out.append(list(calls))
        return job, out

    job, (typed, empty, remembered) = run(go())
    assert [c[0] for c in typed] == ["answer"] and {"label": "Do you have a valid driver's license?", "value": "Yes",
                                                    "remember": True} in typed[0][1]["answers"], typed
    assert empty == [(f"job/{job}/resume", {})], empty
    assert [c[0] for c in remembered] == ["answer"], remembered
    assert {"label": "Employee ID (if previously employed)", "value": "",
            "remember": True} in remembered[0][1]["answers"]
    assert dialogs == []


def test_an_empty_id_box_says_leave_empty_to_skip(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            label = page.locator('label.q:has-text("Employee ID (if previously employed)")')
            note = await label.locator("span.small").inner_text()
            title = await label.locator(".remember").get_attribute("title")
            return note, title

    note, title = run(go())
    assert note == "Leave empty to skip."
    assert "Example Questions" in title and "Your answers page" in title, title


@pytest.mark.parametrize("looks, question", [
    (0, "Submit this application now?"),
    (1, "There is 1 thing to look at on this application. Submit it now anyway?"),
    (2, "There are 2 things to look at on this application. Submit it now anyway?"),
])
def test_submit_is_never_in_more_and_still_asks_first(srv, job_apply_home, monkeypatch, looks, question):
    """...and with things to look at on it, the question says how many first."""
    asked: list[str] = []

    def edit(state):
        ready = _run_of(state, "Example Ready")
        ready["look_at"] = ready["look_at"][:looks]

    async def go():
        async with _page(srv, monkeypatch, "state-ready.json", dialogs=asked, edit=edit) as (page, calls):
            assert await page.locator('[role=menuitem][data-job-act=submit]').count() == 0
            await page.locator('.task:has(h3:has-text("Example Ready")) [data-job-act=submit]').first.click()
            await page.wait_for_timeout(300)
            return list(calls)

    calls = run(go())
    assert asked == [question] and calls == [], (asked, calls)


@pytest.mark.parametrize("looks, pill, over", [
    (0, ["Ready to submit", "info"], None), (1, ["1 thing to look at", "warn"], "Look at this before you submit:"),
    (2, ["2 things to look at", "warn"], "Look at these before you submit:")])
def test_a_ready_card_says_how_many_things_there_are_to_look_at_and_lists_them(srv, job_apply_home, monkeypatch, looks,
                                                                               pill, over):
    """What the desk's look over an application found is on its card in Ready to submit: how many in the row, each one
    in the body as a sentence, whether Submit for me is on or not. One with nothing is Ready to submit."""
    found = []

    def edit(state):
        ready = _run_of(state, "Example Ready")
        ready["look_at"] = ready["look_at"][:looks]
        found.extend(ready["look_at"])

    async def go():
        async with _page(srv, monkeypatch, "state-ready.json", edit=edit) as (page, _):
            return await page.locator('.task:has(h3:has-text("Example Ready"))').first.evaluate("""(t) => {
              const pill = t.querySelector('h3 .pill'), list = t.querySelector('.looks');
              return {pill: [pill.innerText, [...pill.classList].find((c) => c !== 'pill')],
                over: list && list.previousElementSibling.innerText,
                lines: [...t.querySelectorAll('.looks li')].map((l) => l.innerText)}; }""")

    seen = run(go())
    assert seen == {"pill": pill, "over": over, "lines": [f"{s[0].upper()}{s[1:]}." for s in found]}, seen


def test_past_eight_things_to_look_at_the_rest_are_under_and_n_more(srv, job_apply_home, monkeypatch):
    """Every one is on the card: the first eight at once, the rest a press away; the row and the question count them
    all (the second review of the sending check: the ninth was never said anywhere)."""
    asked: list[str] = []

    def edit(state):
        _run_of(state, "Example Ready")["look_at"] = [f"\u201cQuestion {n}\u201d showed \u201c12\u201d"
                                                      for n in range(10)]

    async def go():
        async with _page(srv, monkeypatch, "state-ready.json", dialogs=asked, edit=edit) as (page, _):
            card = page.locator('.task:has(h3:has-text("Example Ready"))').first
            before = await card.locator(".looks li:visible").count()
            await card.locator(".looks-more summary").click()
            said = [await card.locator(".looks-more summary").inner_text(), await card.locator("h3 .pill").inner_text()]
            lines = await card.locator(".looks li:visible").all_inner_texts()
            await card.locator("[data-job-act=submit]").first.click()
            await page.wait_for_timeout(200)
            return before, said, lines

    before, said, lines = run(go())
    assert (before, said) == (8, ["And 2 more", "10 things to look at"]), (before, said)
    assert len(lines) == 10 and "Question 9" in lines[-1], lines
    assert asked == ["There are 10 things to look at on this application. Submit it now anyway?"], asked


def test_every_row_of_a_job_with_things_to_look_at_says_how_many(srv, job_apply_home, monkeypatch):
    """One with a CAPTCHA, or whose Submit is the person's on its own site (LinkedIn's, where the desk asks nothing),
    says so in its row too, on Home and among the openings; one with nothing says what it always did."""
    looks = ["it asks for a resume, and none went in", "your name isn't on any page of it"]

    def edit(state):
        for company in ("Example Captcha", "Example Own Submit"):
            _run_of(state, company)["look_at"] = looks

    async def go():
        async with _page(srv, monkeypatch, "state-stops.json", edit=edit) as (page, _):
            return await page.evaluate("""() => {
              const home = Object.fromEntries([...document.querySelectorAll('.task[data-task] h3')].map((h) => [
                h.querySelector('.small').innerText.replace('· ', '').trim(), h.querySelector('.pill').innerText]));
              const rows = Object.fromEntries((state.listings || []).filter((r) => r.run).map(
                (r) => [r.run.company, new DOMParser().parseFromString(statusPill(r), 'text/html').body.innerText]));
              return {home, rows}; }""")

    seen = run(go())
    for where in seen.values():
        assert where["Example Captcha"] == "CAPTCHA, 2 things to look at", seen
        assert where["Example Own Submit"] == "Your Submit, 2 things to look at", seen
        assert where["Example Not Sent"] != "" and "look at" not in where["Example Not Sent"], seen


def _run_of(state: dict, company: str) -> dict:
    return next(r["run"] for r in state["listings"] if r.get("run") and r["run"]["company"] == company)


# Cards made for the rule below, beside the saved ones: each says a button's name that its kind keeps under More.
# Made-up employers; the words are the desk's own (pipeline.py's sentences for those stops)
_MADE = {
    "Example Begun": dict(need="restarted", code="restarted", left_at_restart=True, reason=RESTART_BEGUN),
    "Example Begun Check": dict(need="check_submit", code="check_submit", left_at_restart=True, reason=RESTART_CHECK),
    "Example Went In": dict(need="stuck", code="site_went_wrong", seen_sent=True, reason=(
        "The page showed an error. Fix it in the desk's browser window, then press Carry on. I didn't try it again, "
        "as its tab says the application went in.")),
    "Example Blocks": dict(need="stuck", code="site_blocks", reason=(
        "Example Blocks's site turned the desk's browser away (Access denied). Open the posting in your own browser "
        "to apply there, or press Carry on to try again later.")),
    "Example Unreachable": dict(need="stuck", code="site_unreachable", reason=(
        "The application went on to a page that couldn't be reached, so the page didn't load. Press Carry on to try "
        "again, or open the posting in your own browser to apply there.")),
    "Example Retry Words": dict(need="stuck", code="site_went_wrong", retry_at=1792800000.0, reason=(
        "Example Retry Words's site had an error. The desk tries again by itself at 3:40 PM, or press Carry on to go "
        "on in its tab now.")),
    # (questions on a card stopped on something else: a file the profile has no place for)
    "Example Gap": dict(need="stuck", code="profile_gap", questions=[
        {"id": "1", "label": "Desired salary", "kind": "text", "required": True}], reason=(
        "The form wants a file (Transcript) and your profile doesn't have one. Add it in Settings, under Resume and "
        "documents, then press Carry on. It also has 1 question your profile doesn't answer.")),
    "Example May Be In": dict(need="check_submit", code="check_submit", reason=(
        "I pressed “Continue”, and the page now says “Thank you for applying”: it may have gone in. Check your email "
        "or the site: if it did, press “I submitted it myself”; if it didn't, press Carry on.")),
}


def _made(state: dict) -> None:
    """The stops state with the cards above added, each a copy of Example Stuck's listing."""
    stuck = next(r for r in state["listings"] if r["company"] == "Example Stuck")
    for i, (name, shape) in enumerate(_MADE.items()):
        row = copy.deepcopy(stuck)
        job = 100 + i
        row.update(company=name, job_id=job, url=f"https://careers.example.com/made/{job}")
        row["run"].update(job_id=job, company=name, paused_at=2000.0 + i, **shape)
        state["listings"].append(row)


# each card's words (its body above its buttons, the questions aside), and every control with where it is drawn
_NAMED = r"""() => {
  const labels = actLabels({job_id: 0, letter: "letter.pdf", posting: "https://example.com/job"});
  const out = {};
  for (const t of document.querySelectorAll('.task[data-task]')) {
    const who = t.querySelector('h3 .small').innerText.replace('· ', '').trim();
    const body = t.querySelector('[data-body]').cloneNode(true);
    body.querySelectorAll('.actions, form, details, .letter-text, .vh').forEach((x) => x.remove());
    const controls = [...t.querySelectorAll('button[data-job-act], a[role=menuitem], .actions a')].map((b) => ({
      text: b.innerText.trim(), more: !!b.closest('.more'), seen: !!b.getClientRects().length, act: b.dataset.jobAct}));
    out[`${who}#${t.parentElement.id}`] = {words: body.innerText, controls};
  }
  return {labels, cards: out};
}"""


def test_a_button_the_cards_words_name_is_never_under_more(srv, job_apply_home, monkeypatch):
    """The review of C3 (W1, M1): a card whose words say "press Report a problem" or "then press Carry on" kept that
    button under More, or had none. Over every card the saved states draw, and the ones made above: each label of the
    page's own table of acts that the card's words say, as written, is a button shown on the card, outside More."""
    async def go():
        seen = {}
        for name, edit in (("state-stops.json", _made), ("state-ready.json", None), ("state-notes.json", None)):
            async with _page(srv, monkeypatch, name, edit=edit) as (page, _):
                seen[name] = await page.evaluate(_NAMED)
        return seen

    seen = run(go())
    checked = set()
    for name, got in seen.items():
        labels = got["labels"]
        assert labels["resume"] == "Carry on" and labels["report"] == "Report a problem", labels
        assert labels["open_posting"] == "Open the posting" and labels["submit"] == "Submit", labels
        for card, c in got["cards"].items():
            assert not any(x["more"] and x["act"] == "submit" for x in c["controls"]), (card, c)
            for label in set(labels.values()):
                if not re.search(rf"(?<![A-Za-z]){re.escape(label)}(?![A-Za-z])", c["words"]):
                    continue
                mine = [x for x in c["controls"] if x["text"] == label]
                if not mine:
                    continue
                assert any(x["seen"] and not x["more"] for x in mine), (name, card, label, c)
                checked.add((card, label))
    # (the cards the review named, each checked)
    for card, label in (("Example Failed#needs", "Report a problem"), ("Example Begun#needs", "I submitted it myself"),
                        ("Example Begun#needs", "Carry on"), ("Example Begun#needs", "Skip job"),
                        ("Example Begun Check#done", "Carry on"), ("Example May Be In#done", "Carry on"),
                        ("Example Went In#needs", "Carry on"),
                        ("Example Blocks#needs", "Open the posting"), ("Example Unreachable#needs", "Carry on"),
                        ("Example Retry Words#needs", "Carry on"), ("Example Gap#needs", "Carry on")):
        assert (card, label) in checked, (card, label, sorted(checked))
    # ("Carry on" isn't said by "Save and carry on": the Questions card has no Carry on at all)
    questions = seen["state-stops.json"]["cards"]["Example Questions#needs"]["controls"]
    assert "Carry on" not in [x["text"] for x in questions], questions
    # (questions on a card stopped on something else: Carry on beside Save and carry on, Show in browser under More)
    gap = seen["state-stops.json"]["cards"]["Example Gap#needs"]["controls"]
    assert [x["text"] for x in gap if not x["more"]][:2] == ["Save and carry on", "Carry on"], gap
    assert [x["text"] for x in gap if x["more"]][0] == "Show in browser", gap


def test_save_and_carry_on_with_nothing_typed_keeps_the_cards_place(srv, job_apply_home, monkeypatch):
    """The review of C3 (W2): Save and carry on with nothing typed is a Carry on, and the card stays in its place while
    the job's next page loads (A3), as an answered one does."""
    def carry(path, state):
        if path == "job/1/resume":
            _run_of(state, "Example Questions").update(status="running", need="")

    async def go():
        async with _page(srv, monkeypatch, "state-stops.json", on_post=carry) as (page, calls):
            await page.locator('.task[data-task="1"] [data-job-act=save]').click()
            await page.wait_for_selector('#needs .task[data-task="1"][data-going]', timeout=5000)
            return list(calls)

    assert run(go()) == [("job/1/resume", {})]


def test_an_open_more_menu_stays_open_on_its_item_when_its_card_is_drawn_again(srv, job_apply_home, monkeypatch):
    """The review of C3 (W2): the card's words change while its More menu is open (the card is drawn anew): the menu
    is open again, the keyboard on the same item. One whose items changed (its words now name one) stays closed."""
    held: dict = {}

    def edit(state):  # (the run whose words change: the desk's state is drawn from it at each refresh)
        held["run"] = _run_of(state, "Example Stuck")

    async def go():
        async with _page(srv, monkeypatch, "state-stops.json", edit=edit) as (page, _):
            task = page.locator('.task:has(h3:has-text("Example Stuck"))')
            job = await task.get_attribute("data-task")
            await task.locator("[data-more-button]").focus()
            await page.keyboard.press("Enter")
            await page.keyboard.press("ArrowDown")
            before = await page.evaluate("() => document.activeElement.dataset.moreItem")
            html = await task.evaluate("(t) => t.dataset.html")
            held["run"]["reason"] = "I couldn't find the button that moves this application on. Look at it there."
            await page.wait_for_function(
                "([j, h]) => document.querySelector(`.task[data-task='${j}']`).dataset.html !== h",
                arg=[job, html], timeout=5000)
            await page.wait_for_timeout(200)
            after = await page.evaluate("""(j) => ({item: document.activeElement.dataset.moreItem || null,
              open: !document.getElementById(`more-${j}`).hidden,
              expanded: document.getElementById(`more-btn-${j}`).getAttribute('aria-expanded')})""", job)
            held["run"]["reason"] = "Press Skip job if it isn't worth it."
            await page.wait_for_function("(j) => !document.querySelector(`#more-${j} [data-more-item=skip]`)", arg=job,
                                         timeout=5000)
            await page.wait_for_timeout(200)
            closed = await page.evaluate("(j) => document.getElementById(`more-${j}`).hidden", job)
            return before, after, closed

    before, after, closed = run(go())
    assert before == "already", before
    assert after == {"item": "already", "open": True, "expanded": "true"}, after
    assert closed is True


def test_the_remember_box_on_an_optional_id_says_what_it_does_to_every_reader(srv, job_apply_home, monkeypatch):
    """The review of C3 (W3): what ticking Remember on an empty optional ID does was only a title, which a keyboard,
    touch or screen reader never gets. The checkbox is described by the same words (unseen), and keeps the title."""
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            return await page.evaluate("""() => {
              const box = document.querySelector('[data-remember="Employee ID (if previously employed)"]');
              const by = box.getAttribute('aria-describedby'), said = by && document.getElementById(by);
              return {said: said ? said.textContent : null, title: box.closest('.remember').title};
            }""")

    seen = run(go())
    want = ("Ticked and left empty, it isn't asked at Example Questions again either. To be asked there again, forget "
            "it on the Your answers page.")
    assert seen == {"said": want, "title": want}, seen


def test_skip_job_from_more_moves_the_keyboard_to_the_next_card_or_the_lists_heading(srv, job_apply_home, monkeypatch):
    """The review of C3 (W4): a choice under More that takes its card out of the list (Skip job) left the keyboard on
    the page itself. It goes to the next card's chevron, or Needs you's heading when none is left."""
    def skip(path, state):
        if path.endswith("/skip"):
            job = int(path.split("/")[1])
            next(r["run"] for r in state["listings"] if r.get("run") and r["job_id"] == job).update(status="skipped",
                                                                                                    need="")

    async def press_skip(page, job):
        await page.locator(f'#more-btn-{job}').focus()
        await page.keyboard.press("Enter")
        assert await page.evaluate("() => document.activeElement.dataset.moreItem") == "skip"
        await page.keyboard.press("Enter")
        await page.wait_for_function(f"() => !document.querySelector('#needs > .task[data-task=\"{job}\"]')",
                                     timeout=5000)
        await page.wait_for_timeout(300)
        return await page.evaluate("""() => { const a = document.activeElement;
          return a.id || (a.dataset.open ? `open:${a.dataset.open}` : a.tagName); }""")

    async def go():
        async with _page(srv, monkeypatch, "state-notes.json", on_post=skip) as (page, _):
            order = await page.evaluate(
                "() => [...document.querySelectorAll('#needs > .task')].map((t) => t.dataset.task)")
            first = await press_skip(page, order[0])
            last = await press_skip(page, order[1])
            return order, first, last

    order, first, last = run(go())
    assert len(order) == 2, order
    assert first == f"open:{order[1]}", (order, first)
    assert last == "needs-h", last


def test_space_on_the_postings_link_in_more_opens_it_and_the_items_are_the_menus_size(srv, job_apply_home,
                                                                                     monkeypatch):
    """The review of C3 (small): Space on "Open the posting" in More (a link) presses it, as Enter does; and the menu's
    items are its own size (32px high, 13.5px), not the card's buttons' (30px, 13px)."""
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json", edit=_made) as (page, _):
            task = page.locator('.task:has(h3:has-text("Example Unreachable"))')
            link = task.locator('a[role=menuitem][data-more-item=open_posting]')
            await link.evaluate(
                "(a) => a.addEventListener('click', (e) => { e.preventDefault(); window.opened = a.href; })")
            await task.locator("[data-more-button]").click()
            size = await task.locator('[role=menuitem][data-job-act=skip]').evaluate(
                "(b) => [getComputedStyle(b).height, getComputedStyle(b).fontSize]")
            await link.focus()
            await page.keyboard.press("Space")
            return size, await page.evaluate("() => window.opened || null")

    size, opened = run(go())
    assert size == ["32px", "13.5px"], size
    assert opened == "https://careers.example.com/made/104", opened

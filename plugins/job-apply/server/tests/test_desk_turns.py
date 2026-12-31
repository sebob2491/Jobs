"""Home's one turn list (desk.html's turns()): what waits for the person, in one order, said in one place (Next), with
one Start that walks it in that order. The order: the job the others wait for, bot checks, sign-ins and emailed codes,
questions, what is left to look at, what the person does on the site and takes long (an assessment, the tax credit
questionnaire), filled applications, then the ones to check whether they went in. Made-up employers only."""

import json
import random
import re
import time

import pytest
from conftest import browser_available, run
from test_desk_home import _chain_desk, _on_chain_page

from job_apply import history

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

_BOX = {"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}
# One job of every group, in the order Start takes them: (employer, the job's run, its part of Next's sentence, the
# seconds the desk reckons it at before it has measured any; None for one it never gives a time)
_EVERY = [
    ("Example First", dict(status="needs_you", need="sign_in", blocking=True), "1 sign-in", 45),
    ("Example Bot", dict(status="needs_you", need="bot_check"), "1 bot check", 30),
    ("Example Code", dict(status="needs_you", need="email_code"), "1 emailed code", 45),
    ("Example Asks", dict(status="needs_you", need="questions", questions=[_BOX]), "1 question", 35),
    ("Example Stuck", dict(status="needs_you", need="stuck"), "1 to look at", 45),
    ("Example Test", dict(status="needs_you", need="stuck", code="assessment"), "an assessment", None),
    ("Example Captcha", dict(status="needs_you", need="captcha"), "1 to submit", 60),
    ("Example Check", dict(status="needs_you", need="check_submit"), "1 to check whether it went in", 60),
]
_SENDS = {"submit", "send_next", "applied", "applied_first", "looks_sent", "applied_after_posting", "already"}
# The job the desk has the person at: the round's or the pass's
_AT = "() => botRound ? botShown : reviewRound ? reviewShown : passOn ? passOn.at : null"
# The keyboard's place, when it is on a button of a job's card
_ON = "() => document.activeElement?.dataset?.jobAct || ''"


def _joined(said: list[str]) -> str:
    return ", ".join(said[:-1]) + " and " + said[-1] if len(said) > 1 else said[0]


def _sentence(left: list) -> str:
    """Next's words for those jobs."""
    parts = []
    for i, (_, _, part, seconds) in enumerate(left):
        if seconds is None:
            last = i == len(left) - 1
            part += ", which takes as long as the site says" if last else " (it takes as long as the site says)"
        parts.append(part)
    total = sum(s for *_, s in left if s)
    minutes = max(1, int(total / 60 + 0.5))
    about = f", about {minutes} minute{'' if minutes == 1 else 's'}" if total else ""
    head = f"Technician at {left[0][0]} needs you{about}" if len(left) == 1 else f"{len(left)} jobs need you{about}"
    first = (f"Start with the sign-in at Example First: {_WAITS} "
             if left[0][0] == "Example First" else "")
    return f"{first}{head}: {_joined(parts)}."


async def _walk(page) -> tuple[list[int], list[str]]:
    """Presses Start, then leaves every job for later with the step's own Next (Go on where asked): the jobs the person
    was brought to, in order, and the card buttons the keyboard was ever on."""
    went: list[int] = []
    keyboard: list[str] = []
    await page.click("[data-act=start-all]")
    for _ in range(40):
        await page.wait_for_timeout(150)
        keyboard.append(await page.evaluate(_ON))
        at = await page.evaluate(_AT)
        if at is not None and (not went or went[-1] != at):
            went.append(at)
        for act in ("bot-next", "review-next", "pass-next"):
            button = page.locator(f"[data-act={act}]")
            if await button.count():
                await button.click()
                break
        else:
            if await page.locator("[data-act=start-go-on]").count():
                await page.wait_for_timeout(1300)  # (Go on isn't taken as its line comes up)
                await page.click("[data-act=start-go-on]")
            elif await page.locator("#waits .notice.info").count():
                break
    return went, keyboard


@pytest.mark.parametrize("first", range(len(_EVERY)), ids=[e[0].split()[1].lower() for e in _EVERY])
def test_next_the_counts_and_starts_walk_agree_whichever_group_is_first(srv, job_apply_home, first):
    left = _EVERY[first:]
    drawn = list(left)
    random.Random(first + 2).shuffle(drawn)  # (the waits' order says nothing about the groups')
    desk, jobs, seen = _chain_desk(srv, {name: dict(shape) for name, shape, *_ in drawn})

    async def body(page, submits):
        await page.wait_for_selector("#next:not([hidden]) [data-act=start-all]")
        out = {"next": await page.inner_text("#next-said"), "title": await page.title(),
               "menu": await page.inner_text("#nav-home"),
               "tiles": [await page.inner_text("#tile-needs .num"), await page.inner_text("#tile-ready .num")],
               "starts": await page.locator("[data-act=start-all]").count(),
               "strip": await page.locator("#waits .waiting").all_inner_texts(),
               "old": await page.locator("[data-act=next-show]").count()}
        out["went"], out["keyboard"] = await _walk(page)
        out["submits"] = list(submits)
        return out

    out = run(_on_chain_page(desk, body))
    assert out["next"] == _sentence(left), out
    filled = sum(1 for _, s, *_ in left if s["need"] in ("captcha", "check_submit"))
    assert out["title"] == f"({len(left)}) Needs you · Job Desk" and out["menu"] == str(len(left)), out
    assert out["tiles"] == [str(len(left) - filled), str(filled)], out
    assert out["starts"] == 1 and out["old"] == 0 and out["strip"] == [], out
    assert out["went"] == [jobs[name] for name, *_ in left], (out, jobs)
    assert not _SENDS & set(out["keyboard"]), out
    assert out["submits"] == [] and seen["sent"] == [], (out, seen)


def test_start_puts_the_keyboard_on_the_first_jobs_own_button(srv, job_apply_home):
    """A card with no box to type in: the keyboard goes to its own button, and the pass does so at each job. A card
    whose main button decides something (Apply anyway) has its opener instead."""
    desk, jobs, seen = _chain_desk(srv, {"Example Stuck": dict(status="needs_you", need="stuck"),
                                         "Example Twice": dict(status="needs_you", need="maybe_duplicate")})

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_function("() => document.querySelector('#needs > .task.now')")
        where = """() => { const a = document.activeElement, t = a.closest('.task');
          return [t && Number(t.dataset.task), a.dataset.jobAct || (a.dataset.openRow ? 'open-row' : '')
            || (a.dataset.open ? 'chevron' : a.tagName)]; }"""
        first = await page.evaluate(where)
        await page.click("#needs-pass [data-act=pass-next]")
        await page.wait_for_function("(id) => document.querySelector('#needs > .task.now')?.dataset.task === id",
                                     arg=str(jobs["Example Twice"]))
        return first, await page.evaluate(where)

    first, then = run(_on_chain_page(desk, body))
    assert first == [jobs["Example Stuck"], "show"], (first, then)
    assert then[0] == jobs["Example Twice"] and then[1] in ("open-row", "chevron"), (first, then)


def test_a_held_enter_on_start_presses_nothing_on_the_card_it_lands_on(srv, job_apply_home):
    desk, jobs, seen = _chain_desk(srv, {"Example Stuck": dict(status="needs_you", need="stuck")})

    async def body(page, submits):
        await page.focus("[data-act=start-all]")
        await page.keyboard.down("Enter")
        for _ in range(20):
            await page.wait_for_timeout(60)
            await page.keyboard.down("Enter")
        await page.keyboard.up("Enter")
        await page.wait_for_timeout(300)

    run(_on_chain_page(desk, body))
    assert seen["shown"] == [], seen


def test_a_bot_check_that_comes_up_during_the_pass_is_walked_before_go_on(srv, job_apply_home):
    desk, jobs, seen = _chain_desk(srv, {"Example Stuck": dict(status="needs_you", need="stuck"),
                                         "Example Later": dict(status="running"),
                                         "Example Ready": dict(status="ready")})
    runs = desk.applier.runs

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_function("() => document.querySelector('#needs > .task.now')")
        later = runs[jobs["Example Later"]]
        later.status, later.need = "needs_you", "bot_check"
        await page.wait_for_function("() => document.querySelectorAll('#needs > .task').length === 2")
        await page.click("#needs-pass [data-act=pass-next]")
        await page.wait_for_selector("#waits [data-act=bot-next]")
        go_on = await page.locator("[data-act=start-go-on]").count()
        await page.click("#waits [data-act=bot-next]")
        await page.wait_for_selector("#waits [data-act=start-go-on]")
        await page.wait_for_timeout(1700)
        return go_on, await page.locator("#waits [data-act=bot-next]").count()

    assert run(_on_chain_page(desk, body)) == (0, 0)
    assert seen["rounds"] == [jobs["Example Later"]] and seen["sent"] == [], seen


def test_start_stays_reachable_under_a_profile_that_lacks_something(srv, job_apply_home, monkeypatch):
    """Next says what the profile lacks first, as before; what waits keeps its one Start, in the strip."""
    from job_apply.desk import Desk

    real = Desk.state
    monkeypatch.setattr(Desk, "state", lambda self: (lambda s: {**s, "profile": {
        **s["profile"], "missing": ["phone"], "first_run": False}})(real(self)))
    desk, jobs, seen = _chain_desk(srv, {"Example Ready": dict(status="ready")})

    async def body(page, submits):
        await page.wait_for_selector("#waits [data-act=start-all]")
        return (await page.inner_text("#next-said"), await page.locator("[data-act=start-all]").count(),
                await page.inner_text("#waits .waiting"))

    said, starts, strip = run(_on_chain_page(desk, body))
    assert said.startswith("Your profile is missing 1 thing.") and starts == 1, (said, starts, strip)
    assert strip.split("\n")[0].startswith(
        "Technician at Example Ready needs you, about 1 minute: 1 to submit."), strip


def test_next_reckons_the_minutes_by_the_persons_own_history(srv, job_apply_home, monkeypatch):
    """The state holds the middle of the person's seconds for each group (history.attention), read again only when the
    history file has changed; the page adds them up, keeping its own for a group not measured yet."""
    now = time.time()
    lines = []
    for i in range(5):
        lines += [{"job_id": i, "outcome": "needs_you", "need": "bot_check", "ended": history.stamp(now - 100)},
                  {"job_id": i, "outcome": "submitted", "ended": history.stamp(now - 50), "active_seconds": 200}]
    history.history_path().write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
    desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check"),
                                         "Example Stuck": dict(status="needs_you", need="stuck")})
    reads: list[int] = []
    real = history.attention
    monkeypatch.setattr(history, "attention", lambda *a, **k: (reads.append(1), real(*a, **k))[1])

    async def body(page, submits):
        await page.wait_for_selector("#next [data-act=start-all]")
        said = await page.inner_text("#next-said")
        await page.wait_for_timeout(1700)  # (refreshes: the file is as it was)
        once = len(reads)
        history.append({"job_id": 50, "outcome": "skipped", "ended": history.stamp(now)})
        await page.wait_for_timeout(1700)
        return said, once, len(reads)

    said, once, after = run(_on_chain_page(desk, body))
    assert said == "2 jobs need you, about 4 minutes: 1 bot check and 1 to look at.", said  # (200 + 45 seconds)
    assert (once, after) == (1, 2), (once, after)


# A card of every kind, by the run that draws it
_CARDS = {"restarted": dict(status="needs_you", need="restarted", code="restarted"),
          "left at restart": dict(status="needs_you", need="stuck", left_at_restart=True),
          "failed": dict(status="failed"), "stuck": dict(status="needs_you", need="stuck"),
          "questions": dict(status="needs_you", need="questions", questions=[_BOX]), "ready": dict(status="ready"),
          "check_submit": dict(status="needs_you", need="check_submit"),
          "submit_failed": dict(status="needs_you", need="submit_failed"),
          "your_submit": dict(status="needs_you", need="your_submit"),
          "captcha": dict(status="needs_you", need="captcha"), "bot check": dict(status="needs_you", need="bot_check"),
          "sign_in": dict(status="needs_you", need="sign_in"), "code": dict(status="needs_you", need="email_code"),
          "tailor": dict(status="needs_you", need="tailor"),
          "cover_letter": dict(status="needs_you", need="cover_letter"),
          "duplicate": dict(status="needs_you", need="maybe_duplicate"),
          "changed": dict(status="needs_you", need="posting_changed", code="posting_changed"),
          "looks sent": dict(status="needs_you", need="stuck", looks_sent=True),
          "seen sent": dict(status="needs_you", need="stuck", seen_sent=True),
          "gave up": dict(status="needs_you", need="stuck", site_gave_up=True)}


def _posts(page) -> list[str]:
    out: list[str] = []
    page.on("request", lambda r: out.append(r.url.split("/api/")[1])
            if r.method == "POST" and "/api/" in r.url and "seen" not in r.url else None)
    return out


def _only_looks(posts: list[str]) -> bool:
    """Nothing posted but a tab shown (and a round's own word of which it is at)."""
    return all(re.fullmatch(r"job/\d+/(show|round)|job/0/round_end", p) for p in posts)


@pytest.mark.parametrize("kind", list(_CARDS))
def test_a_second_enter_after_start_presses_nothing_that_does_anything(srv, job_apply_home, kind):
    """Start puts the keyboard on a card's Show in browser, on the button that opens it, or in its first box: a second
    Enter a moment later (not a held one) never carries on, tries again, sends or marks."""
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS[kind])})

    async def body(page, submits):
        posts = _posts(page)
        await page.focus("[data-act=start-all]")
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(120)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(600)
        return posts

    posts = run(_on_chain_page(desk, body))
    assert _only_looks(posts) and seen["sent"] == [], posts


_PASSED = [k for k in _CARDS if k not in ("ready", "check_submit", "submit_failed", "your_submit", "captcha",
                                          "bot check", "stuck")]


@pytest.mark.parametrize("kind", _PASSED)
def test_a_second_enter_after_the_passs_next_presses_nothing_that_does_anything(srv, job_apply_home, kind):
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS["stuck"]), "Example B": dict(_CARDS[kind])})

    async def body(page, submits):
        posts = _posts(page)
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#needs-pass [data-act=pass-next]")
        await page.focus("[data-act=pass-next]")
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(150)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(600)
        return posts

    posts = run(_on_chain_page(desk, body))
    assert _only_looks(posts) and seen["sent"] == [], posts


def test_the_walk_takes_the_keyboard_from_no_button_the_person_is_on_elsewhere(srv, job_apply_home):
    desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(_CARDS["bot check"]),
                                         "Example A": dict(_CARDS["restarted"]), "Example R": dict(_CARDS["ready"])})

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("[data-act=bot-next]")
        await page.focus("#done .task [data-more-button]")
        bot = desk.applier.runs[jobs["Example Bot"]]
        bot.status, bot.need = "running", ""  # solved: the pass comes to the other card
        await page.wait_for_function("() => document.querySelector('#needs > .task.now')")
        await page.wait_for_timeout(300)
        return await page.evaluate("() => !!document.activeElement.closest('#done .task [data-more-button]')")

    assert run(_on_chain_page(desk, body))


def test_next_keeps_the_keyboard_and_a_press_while_its_sentence_changes(srv, job_apply_home):
    """Only the words are written again when the count or the minutes change: Start stays the same button."""
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS["stuck"]), "Example B": dict(status="running"),
                                         "Example C": dict(status="running")})

    async def body(page, submits):
        def comes(name):
            run_ = desk.applier.runs[jobs[name]]
            run_.status, run_.need = "needs_you", "stuck"

        await page.focus("#next [data-act=start-all]")
        said = await page.inner_text("#next-said")
        comes("Example B")
        await page.wait_for_function("(s) => document.getElementById('next-said').innerText !== s", arg=said)
        focused = await page.evaluate("() => document.activeElement.dataset.act || document.activeElement.tagName")
        box = await page.locator("#next [data-act=start-all]").bounding_box()
        await page.mouse.move(box["x"] + 5, box["y"] + 5)
        await page.mouse.down()
        comes("Example C")
        await page.evaluate("async () => { await refresh(); }")
        await page.mouse.up()
        await page.wait_for_timeout(300)
        return focused, await page.evaluate("() => !!startRun")

    assert run(_on_chain_page(desk, body)) == ("start-all", True)


def test_start_and_the_alert_button_stand_apart(srv, job_apply_home):
    desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(_CARDS["bot check"])})

    async def body(page, submits):
        a = await page.locator("#next [data-act=start-all]").bounding_box()
        b = await page.locator("#next [data-act=alerts]").bounding_box()
        return b["x"] - (a["x"] + a["width"])

    assert run(_on_chain_page(desk, body)) >= 8


_WAITS = ("the other jobs wait until it's done, or until nothing happens in it for 5 minutes.")


def test_next_says_how_long_the_other_jobs_wait(srv, job_apply_home):
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS["sign_in"], blocking=True),
                                         "Example B": dict(_CARDS["stuck"])})

    async def body(page, submits):
        return await page.inner_text("#next-said")

    assert run(_on_chain_page(desk, body)).startswith(f"Start with the sign-in at Example A: {_WAITS} 2 jobs need you")


@pytest.mark.parametrize("kind, said", [
    ("questions", "Technician at Example A needs you, about 1 minute: 1 question."),
    ("ready", "Technician at Example A needs you, about 1 minute: 1 to submit."),
    ("sign_in", "Technician at Example A needs you, about 1 minute: 1 sign-in.")])
def test_one_job_waiting_is_named(srv, job_apply_home, kind, said):
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS[kind])})

    async def body(page, submits):
        return await page.inner_text("#next-said")

    assert run(_on_chain_page(desk, body)) == said


def test_enter_in_a_cards_one_line_box_reloads_nothing(srv, job_apply_home):
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS["questions"])})

    async def body(page, submits):
        posts, moved = _posts(page), []
        page.on("framenavigated", lambda f: moved.append(f.url))
        await page.fill("#needs [data-q]", "two")
        await page.press("#needs [data-q]", "Enter")
        await page.wait_for_timeout(600)
        return posts, moved, await page.input_value("#needs [data-q]")

    assert run(_on_chain_page(desk, body)) == ([], [], "two")


def test_what_the_person_is_typing_never_presses_a_button_of_the_job_the_pass_moves_to(srv, job_apply_home):
    """A job the others wait for takes the pass over while an answer is being typed: the card stays open under the
    cursor, and the rest of the answer, its spaces and Enter, goes in its box."""
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS["questions"]), "Example B": dict(status="running")})

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#needs > .task.now [data-q]")
        await page.focus("#needs [data-q]")
        await page.keyboard.type("two y")
        held = desk.applier.runs[jobs["Example B"]]
        held.status, held.need, held.blocking = "needs_you", "sign_in", True
        await page.wait_for_function("(id) => document.querySelector('#needs > .task.now')?.dataset.task === id",
                                     arg=str(jobs["Example B"]))
        await page.wait_for_timeout(300)
        posts = _posts(page)
        await page.keyboard.type("ears of it")
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(400)
        return posts, await page.input_value("#needs [data-q]"), await page.is_visible("#needs [data-q]")

    assert run(_on_chain_page(desk, body)) == ([], "two years of it", True)


def test_a_card_the_person_is_in_stays_open_when_the_pass_moves(srv, job_apply_home):
    desk, jobs, seen = _chain_desk(srv, {"Example A": dict(_CARDS["stuck"]), "Example B": dict(_CARDS["stuck"]),
                                         "Example C": dict(_CARDS["questions"])})

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        on = int(await page.get_attribute("#needs > .task.now", "data-task"))
        order = await page.evaluate("() => turns().map((t) => t.job)")
        theirs = f'#needs .task[data-task="{order[-1]}"]'  # (the last in turn: the pass goes to the one before it)
        if not await page.is_visible(f"{theirs} [data-body]"):
            await page.click(f"{theirs} [data-open]")
        await page.wait_for_selector(f"{theirs} [data-body] button")
        await page.focus(f"{theirs} [data-body] button")
        gone = desk.applier.runs[on]
        gone.status, gone.need = "running", ""
        await page.wait_for_function("(id) => { const n = document.querySelector('#needs > .task.now');"
                                     " return n && n.dataset.task !== id; }", arg=str(on))
        await page.wait_for_timeout(300)
        return await page.evaluate("(sel) => !!document.activeElement.closest(sel)", theirs)

    assert run(_on_chain_page(desk, body))

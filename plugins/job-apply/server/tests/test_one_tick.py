"""One press that ticks an agreement that is the person's (one_tick; the owner's yes of Dec 11): a job stopped for one
required box that gives up a right, or takes texts about the work, shows that box's words whole on its card, and one
press under them ticks that box in that job. Everything else about such a box stays as it was."""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import threading

import httpx
import pytest
import yaml
from conftest import open_desk, person_browser
from job_apply import config, desk_link, pipeline
from job_apply.desk import Desk
from test_pipeline import run, state, until
from test_sign_agreements import THEIR_DETAILS

CLAUSE = "Zebrawood clause: each of us pays our own fees."  # (words that no card, log or state may ever hold)
SAYS = ("You and Example Fab agree that any dispute between you, whether it began before or after this application, "
        "shall be resolved only by final and binding arbitration before one neutral arbitrator. "
        "You waive your right to a jury trial and to bring or join a class action.")
LONG = " ".join(["Each of us keeps every other right that the law gives, and a court may decide what is left."] * 7)
# (the clause far enough above the box that the question's own line, which quotes its last words as ever, hasn't it)
TEXT = f"<h3>Mutual Arbitration Agreement</h3><p>{CLAUSE}</p><p>{LONG}</p><p>{SAYS}</p>"
BOX = "<label><input type=checkbox required name=arb> I agree *</label>"
AGREES = TEXT + BOX
TEXTS = ("I consent to receive text messages and automated calls from Example Fab about my application, my interviews "
         "and my work schedule at the number I gave.")


def page(form: str, button: str = "Continue") -> str:
    return f"""<!doctype html><title>Apply</title><main><h2>Your application</h2><form onsubmit="return false">{form}
<button type=button onclick="const all=[...document.querySelectorAll('input')];
 if(all.some(i=>i.required&&(i.type==='checkbox'||i.type==='radio'?
   ![...document.getElementsByName(i.name)].some(x=>x.checked):!i.value)))return;
 fetch('/on',{{method:'POST',body:JSON.stringify([...document.querySelectorAll('[name]')]
   .map(i=>[i.name,i.type==='checkbox'||i.type==='radio'?i.checked:i.value]))}})
   .then(()=>location='/after'+location.pathname+location.search)">{button}</button></form></main>"""


class Firm:
    """A made-up employer's site: /job/N, its application's pages (`steps`), then a review page with a Submit."""

    def __init__(self, *steps: str):
        self.posted: list = []
        firm = self

        class Site(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
                firm.posted.append(json.loads(body))
                self.send_response(200)
                self.end_headers()

            def do_GET(self):
                if self.path.endswith(".pdf"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.end_headers()
                    self.wfile.write(b"%PDF-1.4")
                    return
                n = self.path.count("/after")
                if self.path.startswith("/job/"):
                    body = f"<h1>Technician</h1><p>{'words ' * 80}</p><a href='/apply?{self.path[-1]}'>" \
                           "<button>Apply now</button></a>"
                elif n < len(steps):
                    body = page(steps[n])
                else:
                    body = page("<h3>Review</h3><p>First name: Alex</p>", "Submit application")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode())

        self.site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.site.serve_forever, daemon=True).start()

    def job(self, srv, n: int = 1) -> int:
        url = f"http://127.0.0.1:{self.site.server_port}/job/{n}"
        return srv.add_job(url=url, title=f"Technician {n}", company="Example Fab")["job"]["id"]


@contextlib.contextmanager
def the_desk(srv, monkeypatch, *steps: str):
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    monkeypatch.setattr(pipeline, "HANDS_STILL", 0.4)
    firm, desk = Firm(*steps), Desk(srv)
    desk.standalone = True
    try:
        yield firm, desk
    finally:
        firm.site.shutdown()


async def ask(desk, path: str, body=None, key: str | None = None) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=desk.app()), base_url="http://127.0.0.1",
                                 headers={"x-desk-token": desk.token if key is None else key}) as client:
        return await (client.get(path) if body is None else client.post(path, json=body))


async def stopped(desk, job: int, submit: bool = False):
    """The job driven to a stop: its run."""
    r = desk.applier.runs.get(job) or desk.applier.enqueue(job, submit=submit)
    await settled(desk, r)
    return r


async def settled(desk, r) -> None:
    await until(lambda: r.status not in ("queued", "running") and r.job_id not in desk.applier._slots,
                about=state(r))


async def offered(desk, job: int) -> dict:
    return (await ask(desk, f"/api/agreement/{job}")).json().get("offer") or {}


async def press(desk, job: int, offer: dict) -> dict:
    return (await ask(desk, f"/api/agreement/{job}", {"stop": offer.get("stop"), "sha": offer.get("sha")})).json()


def driven(srv, monkeypatch, go, *steps: str):
    """`go(firm, desk)` on a desk whose queue runs."""
    with the_desk(srv, monkeypatch, *steps) as (firm, desk):
        async def all_of_it():
            desk.applier.start()
            try:
                return await go(firm, desk)
            finally:
                await desk.applier.stop()
        return run(all_of_it())


async def ticks(r) -> dict:
    return await r.page.evaluate("Object.fromEntries([...document.querySelectorAll('input')]"
                                 ".map(i => [i.name, i.checked]))")


# ---------------------------------------------------------------------------------- the press
def test_one_press_ticks_that_box_alone_and_the_job_goes_on(srv, monkeypatch):
    """Its words whole, on their own route alone; then that one box ticked, never the optional one beside it."""
    news = "<p><label><input type=checkbox name=news> Send me the newsletter</label></p><p>Thank you.</p>"

    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        assert (r.status, r.code) == ("needs_you", "questions"), state(r)()
        offer = await offered(desk, job)
        assert offer["heading"] == "Mutual Arbitration Agreement", offer
        assert offer["words"] == f"{CLAUSE}\n{LONG}\n{SAYS}\nI agree *", offer
        assert r.public()["agreement"] == "here"
        # (nowhere but there: not in the page's state, the job's log, its stop's record nor a report of it)
        for told in (json.dumps(desk.state()), json.dumps(r.public()), "\n".join(r.log)):
            assert "Zebrawood" not in told
        assert await ticks(r) == {"arb": False, "news": False}
        assert await press(desk, job, offer) == {"ok": True}
        await settled(desk, r)
        assert firm.posted and firm.posted[0] == [["arb", True], ["news", False]], (firm.posted, state(r)())
        assert r.status == "ready", state(r)()
        assert "you read “Mutual Arbitration Agreement” and had the desk tick it" in "\n".join(r.log)
        assert [a["what"] for a in r.agreed] == ["the person's press"]
        assert not [look for look in r.look_at if "agree" in look.lower()], r.look_at
        for told in (json.dumps(desk.state()), "\n".join(r.log)):
            assert "Zebrawood" not in told
        # (nor in any file of the desk's but the saved page itself: its queue, history, answers, the stop's record)
        kept = [p for p in config.home().rglob("*") if p.is_file() and p.suffix in (".json", ".jsonl", ".yaml", ".md")
                and p.name != "snapshot.json"]
        assert kept and not [p.name for p in kept if "Zebrawood" in p.read_text(encoding="utf-8")]
        # (pressed again from a page left open: that stop is over)
        again = await press(desk, job, offer)
        assert again["ok"] is False and "gone on" in again["why"]

    driven(srv, monkeypatch, go, AGREES + news)


def test_a_second_box_and_a_second_job_are_each_asked_again(srv, monkeypatch):
    other = TEXT.replace("Mutual Arbitration Agreement", "Release Agreement").replace(SAYS, (
        "I release Example Fab, its owners and its agents from all liability for any claim that comes from checking my "
        "background, my references and my past work, now and later, whatever they say of me to anyone."))

    async def go(firm, desk):
        one, two = firm.job(srv, 1), firm.job(srv, 2)
        r = await stopped(desk, one)
        first = await offered(desk, one)
        assert await press(desk, one, first) == {"ok": True}
        await settled(desk, r)
        assert r.status == "needs_you", state(r)()
        second = await offered(desk, one)
        assert second["heading"] == "Release Agreement" and second["sha"] != first["sha"], second
        assert (await press(desk, one, {**second, "sha": first["sha"]}))["ok"] is False
        assert (await press(desk, one, {**second, "stop": first["stop"]}))["ok"] is False
        assert await press(desk, one, second) == {"ok": True}
        await settled(desk, r)
        assert r.status == "ready" and len(firm.posted) == 2, state(r)()
        # (another job with the very same words: nothing was remembered)
        r2 = await stopped(desk, two)
        assert r2.status == "needs_you" and r2.code == "questions", state(r2)()
        mine = await offered(desk, two)
        assert mine["sha"] == first["sha"] and mine["stop"] != first["stop"]
        # (one job's stop says nothing of another's)
        assert (await press(desk, two, first))["ok"] is False
        assert await ticks(r2) == {"arb": False}

    driven(srv, monkeypatch, go, AGREES, other + BOX)


@pytest.mark.parametrize("change, shows", [
    ("document.querySelector('form p').textContent += ' And one more thing.'", "one more thing"),
    ("document.querySelector('h3').textContent = 'Another Arbitration Agreement'", "Another"),
    ("document.querySelector('label').remove()", ""),
    ("document.querySelector('form').insertAdjacentHTML('afterbegin', "
     "'<label><input type=checkbox required name=two> I waive my right to a jury trial *</label>')", ""),
    ("document.querySelector('input').checked = true", ""),
    ("document.querySelector('form').insertAdjacentHTML('afterbegin', '<label>City * <input required></label>')", ""),
])
def test_nothing_is_ticked_once_the_page_has_changed(srv, monkeypatch, change, shows):
    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        offer = await offered(desk, job)
        await r.page.evaluate(change)
        before = await ticks(r)
        said = await press(desk, job, offer)
        assert said["ok"] is False and said["why"], said
        now = said["offer"]
        assert (shows in f"{now['heading']} {now['words']}") if shows else now is None, said
        assert await ticks(r) == before and r.status == "needs_you" and not firm.posted and not r.read_held
        if shows:  # (read again, and pressed: that is what they agreed to)
            assert await press(desk, job, now) == {"ok": True}

    driven(srv, monkeypatch, go, AGREES)


def test_two_presses_at_once_are_one(srv, monkeypatch):
    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        offer = await offered(desk, job)
        said = await asyncio.gather(press(desk, job, offer), press(desk, job, offer))
        assert sorted(s["ok"] for s in said) == [False, True], said
        await settled(desk, r)
        assert sum("had the desk tick it" in line for line in r.log) == 1 and len(firm.posted) == 1

    driven(srv, monkeypatch, go, AGREES)


def test_never_while_the_person_is_at_work_in_the_page(srv, monkeypatch):
    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        offer = await offered(desk, job)

        async def typing():
            for _ in range(14):
                await r.page.keyboard.press("Shift")
                await asyncio.sleep(0.1)
        hands = asyncio.ensure_future(typing())
        said = await press(desk, job, offer)
        await hands
        assert said["ok"] is False and "at work in the page" in said["why"], said
        assert await ticks(r) == {"arb": False} and r.status == "needs_you"

    driven(srv, monkeypatch, go, AGREES)


# ------------------------------------------------------------------------ Submit stays the person's
@pytest.mark.parametrize("by", ["person", "autopilot"])
def test_it_is_never_sent_by_the_desk_after_that(srv, monkeypatch, by):
    async def go(firm, desk):
        a = desk.applier
        a.auto_submit, a.settings_read = True, lambda: True
        a.first_checked = a.taken_sends = lambda: True
        job = firm.job(srv)
        r = a.enqueue(job, submit=True, by=by)
        await settled(desk, r)
        offer = await offered(desk, job)
        assert await press(desk, job, offer) == {"ok": True}
        await settled(desk, r)
        sent = 1  # (the step alone)
        assert r.status == "ready" and len(firm.posted) == sent, (state(r)(), firm.posted)
        assert "Submit is yours to press" in r.reason  # (and nothing else holds it)
        assert not r.look_at and firm.posted[0][-1] == ["arb", True], (r.look_at, firm.posted)
        said = await srv.submit_application(job)
        assert said.get("submitted") is not True and len(firm.posted) == sent, said
        # (their own Submit goes)
        a.submit_now(job)
        await until(lambda: len(firm.posted) == sent + 1, about=state(r))

    driven(srv, monkeypatch, go, "<p>Step 1 of 2</p>" + THEIR_DETAILS + AGREES)


def test_a_restart_keeps_its_submit_the_persons(srv, monkeypatch):
    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job, submit=True)
        assert await press(desk, job, await offered(desk, job)) == {"ok": True}
        await settled(desk, r)
        desk.applier._save_queue()
        kept = json.loads((config.home() / pipeline.QUEUE_FILE).read_text(encoding="utf-8"))
        assert [e.get("read") for e in kept["jobs"]] == [True], kept
        again = pipeline.Applier(srv, keep_queue=True)
        again._restore_queue()
        assert again.runs[job].read_held and not again.runs[job].submit

    driven(srv, monkeypatch, go, AGREES)


# ------------------------------------------------------------------------------- never offered
RADIOS = TEXT + "<fieldset><legend>Do you agree to the Mutual Arbitration Agreement? *</legend>{}</fieldset>"
CHOICE = "<label><input type=radio required name=arb value='{0}'> {0}</label>"
NEVER = {
    "a newsletter in it": TEXT + f"<p>You also subscribe to our newsletter.</p>{BOX}",
    "job alerts in it": TEXT + f"<p>We will send you job alerts.</p>{BOX}",
    "a talent community in it": TEXT + f"<p>You join our talent community.</p>{BOX}",
    "marketing texts": "<label><input type=checkbox required name=arb> I consent to receive marketing text messages "
                       "from Example Fab about my application and its offers. *</label>",
    "texts about other jobs": "<label><input type=checkbox required name=arb> I consent to receive text messages from "
                              "Example Fab about my application and other job opportunities. *</label>",
    "texts about nothing said": "<label><input type=checkbox required name=arb> I consent to receive text messages "
                                "from Example Fab. *</label>",
    "a signature under it": AGREES + "<label>Signature <input name=sig></label>",
    "a signature required": AGREES + "<label>Signature * <input name=sig required></label>",
    "begun above another box": TEXT + "<label>Nickname <input name=nick></label><p>The arbitrator's word is the "
                               f"last one, and each of us takes it as it is. {LONG}</p>{BOX}",
    "two boxes": AGREES + BOX.replace("arb", "two").replace("I agree", "I waive my right to a jury trial"),
    "another box wanted": AGREES + "<label>What is your favourite tool? * <input name=tool required></label>",
    "an optional box": TEXT + BOX.replace(" required", "").replace(" *", ""),
    "ordinary terms": "<h3>Terms</h3><p>The site may change its pages. Your answers are kept for a year. "
                      f"{LONG}</p><label><input type=checkbox required name=arb> I accept these site rules *</label>",
    "a plain Yes or No": RADIOS.format(CHOICE.format("Yes") + CHOICE.format("No")),
    "three choices": RADIOS.format("".join(map(CHOICE.format, ("I agree", "I do not agree", "Ask me later")))),
}
IN_A_DOCUMENT = {
    "a link": TEXT + f'<p><a href="/a.pdf">Mutual Arbitration Agreement</a></p>{BOX}',
    "only a link": '<label><input type=checkbox required name=arb> I agree to the <a href="/a">Mutual Arbitration '
                   "Agreement</a> *</label>",
    "a PDF on the page": TEXT + f'<embed src="/a.pdf" width=300 height=300>{BOX}',
    "a cut text": TEXT + f"<p>You also agree that …</p>{BOX}",
    "a button that shows more": TEXT + f"<button type=button>Read the full agreement</button>{BOX}",
    "folded shut": TEXT + f"<details><summary>More</summary><p>{LONG}</p></details>{BOX}",
    "named and not there": "<label><input type=checkbox required name=arb> I have read and agree to the Mutual "
                           "Arbitration Agreement *</label>",
    "attached": TEXT + f"<p>See the attached agreement for the rest.</p>{BOX}",
}


@pytest.mark.parametrize("case", [*NEVER, *IN_A_DOCUMENT])
def test_it_is_not_offered(srv, monkeypatch, case):
    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        got = (await ask(desk, f"/api/agreement/{job}")).json()
        assert got["offer"] is None, got
        assert r.public()["agreement"] == ("document" if case in IN_A_DOCUMENT else ""), (case, state(r)())
        assert ("in a document" in got["why"]) == (case in IN_A_DOCUMENT), got
        if r.status == "needs_you":
            said = await press(desk, job, {"stop": r.paused_at, "sha": ""})
            assert said["ok"] is False and r.status == "needs_you"
            assert (await ticks(r)).get("arb") is not True

    driven(srv, monkeypatch, go, {**NEVER, **IN_A_DOCUMENT}[case])


FRAME = f"<iframe srcdoc=\"<h3>Arbitration Agreement</h3><p>{SAYS}</p><p>{CLAUSE}</p>\" width=500 height=200></iframe>"
WHOLE = {  # where its words stand, and what of them the card must show
    "beside it": (AGREES, SAYS),
    "in a scrolling box": (f'<h3>Arbitration Agreement</h3><div style="height:40px;overflow:auto"><p>{SAYS}</p>'
                           f"<p>{LONG}</p><p>{CLAUSE}</p></div>{BOX}", LONG),
    "in a box to read": (f"<h3>Arbitration Agreement</h3><textarea readonly rows=2>{SAYS} {CLAUSE}</textarea>{BOX}",
                         SAYS),
    "in a frame": (FRAME + BOX, SAYS),
    "in its own label": (f"<label><input type=checkbox required name=arb> {TEXTS} *</label>", TEXTS),
    "a choice beside a decline": (RADIOS.format(CHOICE.format("I agree") + CHOICE.format("I do not agree")), SAYS),
    "one choice alone": (RADIOS.format(CHOICE.format("I agree")), SAYS),
    # (Matheson's form: a question of another box above it, whose words are that box's)
    "under another question": ("<fieldset><legend>Have you signed a non-compete agreement with another employer?"
                               "</legend><label><input type=radio name=q value=Yes> Yes</label><label><input "
                               f"type=radio name=q value=No> No</label></fieldset>{AGREES}", SAYS),
    "a mail address in it": (TEXT + f'<p>Ask <a href="mailto:hr@example.com">hr@example.com</a>.</p>{BOX}', SAYS),
}


@pytest.mark.parametrize("case", list(WHOLE))
def test_its_words_are_read_whole_wherever_they_stand(srv, monkeypatch, case):
    form, words = WHOLE[case]

    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        offer = await offered(desk, job)
        assert words in offer.get("words", ""), (offer, state(r)(), r.questions)
        assert CLAUSE in offer["words"] or words == TEXTS
        assert await press(desk, job, offer) == {"ok": True}
        await settled(desk, r)
        if "readonly" not in form:  # (the desk still leaves such a page's Continue to the person)
            assert r.status == "ready" and ["arb", True] in firm.posted[0], (firm.posted, state(r)(), r.questions)
        if words == TEXTS:  # (no heading: none of its words in the log)
            assert "you read the agreement on its page and had the desk tick it" in "\n".join(r.log)

    driven(srv, monkeypatch, go, form)


@pytest.mark.parametrize("how", ["dry_run", "never_submit", "test_identity", "inside Claude"])
def test_never_in_practice_mode_for_the_test_identity_nor_inside_claude(srv, monkeypatch, how):
    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        offer = await offered(desk, job)
        assert offer and r.status == "needs_you", state(r)()
        if how == "dry_run":
            prof = yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))
            prof.setdefault("settings", {})["submit_mode"] = "dry_run"
            config.profile_path().write_text(yaml.safe_dump(prof), encoding="utf-8")
        elif how == "never_submit":
            monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
        elif how == "test_identity":
            monkeypatch.setattr(config, "live_test_identity", lambda email: True)
            with config.profile_path().open("a", encoding="utf-8") as f:  # (read again)
                f.write("\n")
        else:
            desk.standalone = False
        assert (await ask(desk, f"/api/agreement/{job}")).json().get("offer") is None
        said = await ask(desk, f"/api/agreement/{job}", {"stop": offer["stop"], "sha": offer["sha"]})
        assert said.json().get("ok") is not True
        assert await ticks(r) == {"arb": False} and r.status == "needs_you"

    driven(srv, monkeypatch, go, AGREES)


def test_only_the_desks_own_page_may_press_it(srv, monkeypatch):
    """Not without the page's key, nor with the one another process of Claude's holds; no tool is handed it."""
    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        offer = await offered(desk, job)
        for key in ("", desk.link_key):
            for body in (None, {"stop": offer["stop"], "sha": offer["sha"]}):
                assert (await ask(desk, f"/api/agreement/{job}", body, key=key)).status_code == 403
        assert r.status == "needs_you" and await ticks(r) == {"arb": False}
        assert not [name for name in desk_link.LINKED if "agree" in name or "tick" in name]

    driven(srv, monkeypatch, go, AGREES)


# ------------------------------------------------------------------------------------ the card
def test_the_card_shows_the_words_and_its_button(srv, monkeypatch):
    """The heading, the words as plain text in a block a keyboard reaches, the button under them and not in the main
    colour; Show in browser and Carry on as ever. The page's own markup is never drawn."""
    form = AGREES.replace(CLAUSE, CLAUSE + " &lt;img src=x onerror=boom()&gt;")

    async def go(firm, desk):
        job = firm.job(srv)
        r = await stopped(desk, job)
        await desk.start(port=0, open_browser=False)
        async with person_browser() as browser:
            tab = await browser.new_page()
            await open_desk(tab, desk)
            card = tab.locator(f'.task[data-task="{job}"]')
            words = card.get_by_role("region", name="Mutual Arbitration Agreement")
            await words.wait_for(timeout=15000)
            said = await words.inner_text()
            assert SAYS in said and "<img src=x onerror=boom()>" in said and await words.locator("img").count() == 0
            assert await words.get_attribute("tabindex") == "0"
            assert await words.evaluate("e => getComputedStyle(e).overflowY") == "auto"
            tick = card.get_by_role("button", name="I have read this. Tick it for this job.")
            assert "primary" not in (await tick.get_attribute("class") or "")
            assert await tick.evaluate("(b) => !b.closest('.actions')")
            assert await card.get_by_role("button", name="Show in browser").count()
            await tick.click()
            await until(lambda: r.status == "ready", about=state(r))
            assert firm.posted[0] == [["arb", True]]
            await tab.close()
        await desk.stop()

    driven(srv, monkeypatch, go, form)

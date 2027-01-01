"""The person at work in the page the desk is about to send by itself (browser_hands, OwnPress.in_their_hands): their
own press of its Submit goes once, what they are typing is never sent half way, and nothing the site sends of its own
accord holds an ordinary application."""

import asyncio
import contextlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import run
from test_autopilot import (STEP, THANKED, _form, needs_browser, next_start, sending, state, step_two, until)

from job_apply import browser_hands, pipeline
from job_apply.browser_tabs import own_click
from job_apply.pipeline import Applier
from job_apply.review_check import Look

BOXES = ('<label for="fn">First Name *</label><input id="fn" name="fn" required><label for="ln">Last Name *</label>'
         '<input id="ln" name="ln" required>')
MORE = '<label for="more">Anything else? (optional)</label><textarea id="more" name="more"></textarea>'


def page(boxes: str = BOXES, script: str = "", foot: str = "") -> str:
    return ('<html><head><title>Acme Fab application</title></head><body><h1>Apply: Field Service Engineer</h1><form '
            f'id="f" method="post" action="/sent">{boxes}<button id="s" type="submit">Submit Application</button>'
            f'</form>{foot}<script>{script}</script></body></html>')


class Site:
    """An employer's server on this machine: a request cut off by a move to the next page ends as on a real one (a
    routed one, held, doesn't)."""

    def __init__(self, pages: dict[str, str], slow: dict[str, float]):
        self.posts: list[tuple[str, str]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def say(self, body: str) -> None:
                with contextlib.suppress(OSError):
                    self.send_response(200)
                    self.send_header("content-type", "text/html")
                    self.send_header("content-length", str(len(body.encode())))
                    self.end_headers()
                    self.wfile.write(body.encode())

            def do_GET(self):
                self.say(pages.get(self.path, "<h1>None</h1>"))

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                site.posts.append((self.path, body.decode(errors="replace")))
                time.sleep(slow.get(self.path, 0))
                self.say(pages.get("POST " + self.path, "{}"))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads, self.server.block_on_close = True, False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.at = f"http://127.0.0.1:{self.server.server_port}"

    def sent(self) -> list[str]:
        return [body for path, body in self.posts if path == "/sent"]


def goes(srv, home, site: Site, who: str, meanwhile=None, then=None):
    one = srv.add_job(url=f"{site.at}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, home).applier

    async def go():
        await srv.browser.page()
        a.start()
        hand = asyncio.create_task(meanwhile(srv, a)) if meanwhile else None
        try:
            r = a.enqueue(one, submit=True, by=who)
            await until(lambda: r.status not in ("queued", "running") and r.job_id not in a._slots, timeout=100,
                        about=state(r))
            if then is not None:  # (what the person presses on its card)
                then(a, r)
                await until(lambda: r.status not in ("queued", "running") and r.job_id not in a._slots, timeout=100,
                            about=state(r))
            return r
        finally:
            if hand is not None:
                hand.cancel()
            await a.stop()

    try:
        return run(go())
    finally:
        site.server.shutdown()


BG = 'fetch("/bg",{method:"POST",body:"x"})'
OF_ITS_OWN = {
    # (the resume sent to the site to be read as it's chosen, on a one-page form)
    "resume read": ({"/apply/1": page('<label for="cv">Resume *</label><input type="file" id="cv" name="cv" required>'
                                      + BOXES, "cv.onchange=()=>{const d=new FormData();d.append('r',cv.files[0]);"
                                               "fetch('/bg',{method:'POST',body:d})}")}, 6),
    "box saved as it's left": ({"/apply/1": page(script=f'f.addEventListener("change",()=>{BG})')}, 6),
    "kept open": ({"/apply/1": page(script=BG)}, 40),
    # (the site's own counter at each click, cut off as the step goes on)
    "clicks counted": ({"/apply/1": _form("Acme Fab", button="Continue").replace(
        "</body>", f'<script>document.addEventListener("click",()=>{BG})</script></body>'),
        "POST /posted": step_two(button="Submit Application")}, 0.3),
}


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("what", OF_ITS_OWN)
def test_what_a_site_sends_of_its_own_accord_holds_nothing(srv, job_apply_home, what, who):
    pages, slow = OF_ITS_OWN[what]
    site = Site({**pages, "POST /sent": THANKED}, {"/bg": slow})
    r = goes(srv, job_apply_home, site, who)
    assert r.status == "submitted" and len(site.sent()) == 1, (r.reason, r.look_at, r.log, site.posts)
    assert any(path == "/bg" for path, _ in site.posts)


async def as_its_filled(srv):
    """The tab with the application in it, once the desk has filled its boxes."""
    while True:
        for tab in srv.browser._ctx.pages if srv.browser._ctx else []:
            with contextlib.suppress(Exception):
                if await tab.evaluate("() => !!(fn.value && ln.value)"):
                    return tab
        await asyncio.sleep(0.02)


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("gap", [0.15, 1.0])
def test_what_they_are_typing_is_never_sent_half_way(srv, job_apply_home, who, gap):
    """The person types in an optional box as the desk is about to send it: it waits for them to be still, looks the
    page over again, and what goes is what they ended with."""
    said = "I can start Monday."

    async def person(srv, a):
        tab = await as_its_filled(srv)
        await tab.focus("#more")
        for letter in said:
            await tab.keyboard.type(letter)
            await asyncio.sleep(gap)

    site = Site({"/apply/1": page(BOXES + MORE), "POST /sent": THANKED}, {})
    r = goes(srv, job_apply_home, site, who, person)
    assert all(said.replace(" ", "+") in body for body in site.sent()), (site.sent(), r.log)
    assert r.status == "submitted" and len(site.sent()) == 1, (r.status, r.reason, r.look_at, r.log)
    assert any("at work in the page, so I'm waiting" in line for line in r.log), r.log


PRESSED = {
    # their press of the page's own Submit, on a site that takes its time over it
    "a form": ("", 6),
    "a form that shows nothing": ('f.onsubmit=async e=>{e.preventDefault();await fetch("/sent",{method:"POST"})}', 6),
    # (and one that checks it all first)
    "sent late": ('f.onsubmit=e=>{e.preventDefault();setTimeout(()=>fetch("/sent",{method:"POST"}),3000)}', 1),
}


@needs_browser
@pytest.mark.parametrize("key", [False, True])
@pytest.mark.parametrize("how", PRESSED)
def test_their_own_press_there_goes_once(srv, job_apply_home, monkeypatch, how, key):
    """The person presses the page's Submit (or Enter in a box) as the desk looks it over: theirs alone goes, and the
    card asks whether it went in, in words that are true."""
    script, slow = PRESSED[how]
    site = Site({"/apply/1": page(script=script), "POST /sent": THANKED}, {"/sent": slow})

    async def person(srv, a):
        real, done = a._last_looked_over, []

        async def look(r, press):
            out = await real(r, press)
            if not done:
                done.append(await (r.page.press("#ln", "Enter") if key else r.page.click("#s", no_wait_after=True)))
            return out

        a._last_looked_over = look

    r = goes(srv, job_apply_home, site, "person", person)
    assert len(site.sent()) == 1, (site.posts, r.log)
    assert (r.status, r.need, r.pressed_before) == ("needs_you", "check_submit", True), (r.reason, r.log)
    assert "You pressed its \u201cSubmit Application\u201d yourself" in r.reason, r.reason
    assert next_start(srv).runs[r.job_id].reason == pipeline.RESTART_YOURS


@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("how", PRESSED)
@pytest.mark.parametrize("after", [0, 0.3, 0.6])
def test_their_press_as_soon_as_the_boxes_are_full_goes_once(srv, job_apply_home, how, after):
    """The person presses the page's Submit while the desk is still at its own looks, before it is about to send."""
    script, slow = PRESSED[how]
    site = Site({"/apply/1": page(script=script), "POST /sent": THANKED}, {"/sent": slow})

    async def person(srv, a):
        tab = await as_its_filled(srv)
        await asyncio.sleep(after)
        await tab.click("#s", no_wait_after=True)

    r = goes(srv, job_apply_home, site, "person", person)
    assert len(site.sent()) == 1, (site.posts, r.log)
    # (a plain form's page after it may be there before the desk is done looking: then its own words say that it went)
    assert (r.status, r.need) == ("needs_you", "check_submit") or how == "a form" and (
        r.status == "submitted" and r.marked and "says" in r.reason), (r.reason, r.look_at, r.log)


@needs_browser
def test_their_press_during_the_last_look_is_never_called_ready(srv, job_apply_home, monkeypatch):
    """The page's Submit pressed by the person while the desk looks the page over right before it sends: the look finds
    a page on its way out, and the card said "press Submit" of an application already sent."""
    real, looks = Applier._to_look_at, []

    async def pressed_meanwhile(self, r, data):
        looks.append(await real(self, r, data))
        if len(looks) < 2:
            return looks[-1]
        await r.page.click("#s", no_wait_after=True)
        await asyncio.sleep(0.5)
        return [Look("unread")]

    monkeypatch.setattr(Applier, "_to_look_at", pressed_meanwhile)
    site = Site({"/apply/1": page(script=PRESSED["a form"][0]), "POST /sent": THANKED}, {"/sent": 3})

    async def person(srv, a):
        await as_its_filled(srv)

    r = goes(srv, job_apply_home, site, "person", person)
    assert len(looks) == 2 and len(site.sent()) == 1, (looks, site.posts, r.log)
    assert (r.status, r.need) == ("needs_you", "check_submit") or r.status == "submitted", (r.reason, r.log)


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_what_they_did_before_the_desk_was_done_filling_is_waited_for_too(srv, job_apply_home, monkeypatch, who):
    """The person fills an optional box and leaves it while the desk is still at its own: the site is still saving that
    when the desk is done, and it was sent all the same, as what went before then was never counted (a busy machine)."""
    monkeypatch.setattr(pipeline, "ANSWER_WAIT", 2)
    theirs, done = asyncio.Event(), browser_hands.Hands.desk_done

    async def late(self, *args):
        await theirs.wait()
        await done(self, *args)

    monkeypatch.setattr(browser_hands.Hands, "desk_done", late)

    async def person(srv, a):
        tab = await as_its_filled(srv)
        await tab.focus("#more")
        await tab.keyboard.type("ab")
        await tab.keyboard.press("Tab")
        while not any(path == "/bg" for path, _ in site.posts):
            await asyncio.sleep(0.02)
        theirs.set()

    site = Site({"/apply/1": page(BOXES + MORE, f'more.addEventListener("change",()=>{BG})'), "POST /sent": THANKED},
                {"/bg": 60})
    r = goes(srv, job_apply_home, site, who, person)
    assert not site.sent() and r.status == "ready", (r.reason, r.log)
    assert "the site was still working on something you did" in " ".join(r.look_at), r.look_at


@needs_browser
def test_a_box_of_theirs_the_site_never_answers_is_said_in_true_words(srv, job_apply_home, monkeypatch):
    """What the person put in is still being saved by the site after the longest wait: it's left to them."""
    from job_apply import pipeline

    monkeypatch.setattr(pipeline, "ANSWER_WAIT", 2)

    async def person(srv, a):
        tab = await as_its_filled(srv)
        await tab.focus("#more")
        await tab.keyboard.type("ab", delay=300)
        await tab.keyboard.press("Tab")

    site = Site({"/apply/1": page(BOXES + MORE, f'more.addEventListener("change",()=>{BG})'), "POST /sent": THANKED},
                {"/bg": 60})
    r = goes(srv, job_apply_home, site, "person", person)
    assert not site.sent() and r.status == "ready", (r.reason, r.log)
    assert r.look_at == ["the site was still working on something you did in its page as the desk was about to send it"]


@needs_browser
def test_hands_are_heard_in_a_frame_and_on_the_next_page_and_the_page_sees_nothing(srv, job_apply_home):
    """The listener's own reach: a form in another site's frame, the page the tab goes on to, a page that patched its
    own addEventListener; the desk's fills by value aren't heard, nor is a click a page's script makes."""
    frame = ('<form method="post" action="https://boards.smallvendor.example/next"><input id="x"><button id="b" '
             'data-ja-id="f1-7">Send it</button></form>')
    top = ('<script>EventTarget.prototype.addEventListener=()=>{throw 1}</script><input id="y"><button id="c">Go'
           '</button><iframe id="fr" src="https://boards.smallvendor.example/f"></iframe>')

    async def go():
        tab = await srv.browser.page()

        async def answer(route):
            await route.fulfill(status=200, content_type="text/html", body=frame if "smallvendor" in route.request.url
                                else '<button id="n">Next page</button>' if "/2" in route.request.url else top)

        await srv.browser._ctx.route("https://**.example/**", answer)
        await tab.goto(f"{STEP}/apply/1")
        await tab.frame_locator("#fr").locator("#b").wait_for()
        hands = browser_hands.Hands(tab)
        try:
            await hands.listen()
            await tab.fill("#y", "typed by value")
            await tab.evaluate("document.getElementById('c').click()")
            assert not hands.acts and not hands.buttons
            await tab.frame_locator("#fr").locator("#b").click()
            await until(lambda: hands.pressed("f1-7", ""), about=lambda: str(hands.buttons))
            assert hands.busy(5) and not hands.pressed("", "") and hands.pressed("other", "Send it")
            assert await tab.evaluate("typeof __jaHand + typeof __jaHands") == "undefinedundefined"
            hands.afresh()
            assert not hands.busy(5) and not hands.buttons
            await tab.goto(f"{STEP}/apply/2")
            await tab.click("#n")
            await until(lambda: hands.pressed("", "Next page"), about=lambda: str(hands.buttons))
            await tab.focus("#n")
            await hands.desk_done()  # (what they typed until then isn't theirs for sure; the button they pressed is)
            assert not hands.busy(5) and hands.pressed("", "Next page")
        finally:
            await hands.let_go()
        n = len(hands.acts)
        await tab.click("#n")
        await asyncio.sleep(0.3)
        assert len(hands.acts) == n  # (let go)

    run(go())


@pytest.mark.parametrize("button", [{"id": "a7", "words": "Submit"}, {}])
def test_the_desks_own_press_heard_late_is_no_act_of_the_persons(button):
    """On a busy computer the events of the desk's own press are heard once it is over (a site walk held its send so,
    once in 14 runs): each is taken for the desk's once, and the next is the person's."""
    class Tab:
        pass

    hands = browser_hands.Hands(Tab())
    own_click(hands.tab)
    said = [{"payload": json.dumps({"kind": "pointerdown"})}, {"payload": json.dumps({"kind": "click", **button})}]
    for event in said:
        hands._heard(event)
    assert not hands.busy(5) and not hands.pressed("a7", "Submit")
    for event in said:
        hands._heard(event)
    assert hands.busy(5) and hands.pressed("a7", "Submit") is bool(button)


CONT = {"/apply/1": _form("Acme Fab", button="Continue")}
AS_ITS_SENT = ('f.onsubmit=async e=>{e.preventDefault();await fetch("/sent",{method:"POST",body:new FormData(f)});'
               'document.body.innerHTML="<h1>Thank you for applying</h1>"}')
REVIEW = '<h2>Review your application</h2><p>First Name: Sam</p><p>Last Name: Rivera</p><div id="r"></div>'
# (its sections drawn one after another, as a review page read from the site does)
DRAWN = (';let n=0;const k=setInterval(()=>{r.insertAdjacentHTML("beforeend","<h3>Section "+n+"</h3><p>Work</p>");'
         "if(++n>9)clearInterval(k)},300)")


async def the_tab(srv, js: str):
    """The tab whose page says yes to that script."""
    while True:
        for tab in srv.browser._ctx.pages if srv.browser._ctx else []:
            with contextlib.suppress(Exception):
                if await tab.evaluate(js):
                    return tab
        await asyncio.sleep(0.02)


@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("script, after", [(AS_ITS_SENT, 0.6), (AS_ITS_SENT + DRAWN, 0.6), (AS_ITS_SENT + DRAWN, 1.5)])
def test_their_press_on_the_page_the_desks_continue_led_to_goes_once(srv, job_apply_home, script, after, who):
    """The review page shows after the desk's own Continue, and the person presses its Submit while the desk is still
    reading it: theirs alone goes."""
    review = page(REVIEW, script).replace('id="s"', 'id="s" style="position:fixed;top:8px;right:8px"')
    site = Site({**CONT, "POST /posted": review, "POST /sent": THANKED}, {"/sent": 6})
    pressed_first = []

    async def person(srv, a):
        tab = await the_tab(srv, "() => !!document.querySelector('#s') && !document.querySelector('#fn, #first')"
                                 " && document.title.includes('application') && !!document.querySelector('#r')")
        await asyncio.sleep(after)
        pressed_first.append(not site.sent())
        await tab.click("#s", no_wait_after=True)

    r = goes(srv, job_apply_home, site, who, person)
    assert pressed_first == [True] and len(site.sent()) == 1, (site.posts, r.log)
    assert (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.log)
    assert "You pressed its \u201cSubmit Application\u201d yourself" in r.reason, r.reason


@pytest.mark.slow
@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("gap", [0.15, 0.6])
def test_what_they_are_typing_on_a_step_is_never_gone_on_with_half_way(srv, job_apply_home, who, gap):
    """The person writes in an optional box of the first of two steps: its Continue waits for them, and the step is
    saved with what they ended with."""
    said = "I can start Monday, and work nights."

    async def person(srv, a):
        tab = await as_its_filled(srv)
        await tab.focus("#more")
        for letter in said:
            await tab.keyboard.type(letter)
            await asyncio.sleep(gap)

    step = page(BOXES + MORE).replace("Submit Application", "Continue").replace("/sent", "/posted")
    site = Site({"/apply/1": step, "POST /posted": page(REVIEW), "POST /sent": THANKED}, {})
    r = goes(srv, job_apply_home, site, who, person)
    saved = [body for path, body in site.posts if path == "/posted"]
    assert len(saved) == 1 and "nights." in saved[0], (saved, r.log)
    assert r.status == "submitted" and len(site.sent()) == 1, (r.status, r.reason, r.look_at, r.log)


@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("steps, after", [(1, 0), (1, 0.6), (2, 0.3)])
def test_their_press_of_a_continue_that_sends_goes_once(srv, job_apply_home, steps, after, who):
    """A last step whose Continue is what sends it, the person pressing it as the desk is about to: once, and nothing is
    said to be the desk's press."""
    last = page(script=AS_ITS_SENT).replace("Submit Application", "Continue")
    pages = {"/apply/1": last} if steps == 1 else {**CONT, "POST /posted": last}
    site = Site({**pages, "POST /sent": THANKED}, {"/sent": 6})
    late = []

    async def person(srv, a):
        tab = await as_its_filled(srv) if steps == 1 else await the_tab(
            srv, "() => !!(fn.value && ln.value) && document.body.innerHTML.includes('f.onsubmit')")
        # (on a slow machine the desk's press may have landed before theirs: theirs is then a second one, their own, on
        # a page that still shows the button. The desk's is one all the same. The page itself says which came first:
        # theirs is the one at the button's corner)
        await tab.evaluate("""() => { window.others = 0; window.before = null; window.addEventListener('click', (e) => {
            const at = s.getBoundingClientRect();
            if (e.clientX - at.left < 6 && e.clientY - at.top < 6) window.before = window.others; else window.others++;
        }, true); }""")
        await asyncio.sleep(after)
        await tab.click("#s", no_wait_after=True, position={"x": 3, "y": 3})
        late.append(await tab.evaluate("() => window.before"))

    r = goes(srv, job_apply_home, site, who, person)
    assert late in ([0], [1]) and 1 <= len(site.sent()) <= 1 + late[0], (late, len(site.sent()), r.log)
    assert (r.status == "submitted" and r.marked and "says" in r.reason
            or r.need == "check_submit" and r.reason.startswith("You pressed")), (r.reason, r.log)
    # (heard as the desk's own where it landed inside the desk's press: the card says whose it was all the same)
    assert any("you pressed \u201cContinue\u201d yourself" in line for line in r.log) \
        or r.reason.startswith("You pressed"), r.log


RICH = {
    "an editor": '<label>Cover letter (optional)</label><div id="more" class="ql-editor" contenteditable="true" '
                 'style="min-height:80px;border:1px solid"><p><br></p></div><input type="hidden" name="more" id="hm">',
    "a web component": '<cover-letter id="host"></cover-letter><input type="hidden" name="more" id="hm">',
    "an editor's own frame": '<iframe id="fr" style="height:80px"></iframe><input type="hidden" name="more" id="hm">',
}
RICH_JS = {
    "an editor": 'more.addEventListener("input",()=>{hm.value=more.innerText})',
    "a web component": 'const h=document.getElementById("host"),t=h.attachShadow({mode:"open"});t.innerHTML="<label>'
                       'Cover letter (optional) <textarea id=more></textarea></label>";'
                       't.getElementById("more").addEventListener("input",e=>{hm.value=e.target.value})',
    "an editor's own frame": 'const d=fr.contentDocument;d.body.id="more";d.designMode="on";'
                             'd.addEventListener("input",()=>{hm.value=d.body.innerText})',
}


@pytest.mark.slow
@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("gap", [0.7, 2.0])
@pytest.mark.parametrize("how", RICH)
def test_what_they_are_writing_in_an_editor_is_never_sent_half_way(srv, job_apply_home, how, gap):
    """A box the desk's form reader knows nothing of (a cover letter's editor, a web component's), a pause between the
    words longer than the desk's last look."""
    site = Site({"/apply/1": page(BOXES + RICH[how], RICH_JS[how]), "POST /sent": THANKED}, {})

    async def person(srv, a):
        tab = await as_its_filled(srv)
        spot = tab.frame_locator("#fr") if "frame" in how else tab
        await spot.locator("#more").click()
        for word in "I have worked with vacuum pumps for years".split():
            await tab.keyboard.type(word + " ", delay=40)
            await asyncio.sleep(gap)

    r = goes(srv, job_apply_home, site, "person", person)
    assert len(site.sent()) == 1 and "for" in site.sent()[0] and "years" in site.sent()[0], (site.sent(), r.log)


@needs_browser
@pytest.mark.real_waits
def test_a_page_that_puts_its_cursor_in_a_box_holds_nothing(srv, job_apply_home):
    """The cursor in a box the desk left empty, put there by the page: no one's typing there."""
    site = Site({"/apply/1": page(BOXES + MORE, "setInterval(()=>more.focus(),200)"), "POST /sent": THANKED}, {})
    r = goes(srv, job_apply_home, site, "person")
    assert r.status == "submitted" and len(site.sent()) == 1, (r.reason, r.log)
    assert not any("waiting" in line for line in r.log), r.log


@needs_browser
def test_their_press_as_the_desk_looks_the_last_page_over_is_said(srv, job_apply_home):
    """Their press takes the page on in the middle of the desk's look, which finds it couldn't be looked over: the card
    asks whether it went in, and offers no Submit of an application that has gone."""
    site = Site({"/apply/1": page(), "POST /sent": THANKED}, {"/sent": 1})

    async def person(srv, a):
        real = a._to_look_at

        async def look(r, data):
            await r.page.click("#s")
            return await real(r, data)

        a._to_look_at = look

    r = goes(srv, job_apply_home, site, "person", person)
    assert len(site.sent()) == 1 and (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.look_at, r.log)


@needs_browser
@pytest.mark.real_waits
def test_a_page_that_says_it_went_in_after_their_press_is_never_a_step_button_not_found(srv, job_apply_home):
    """A review page's plain form, sent by the person as the desk begins to read it: the thank-you page is there before
    the desk is done, and the card says what happened."""
    review = page(REVIEW).replace('id="s"', 'id="s" style="position:fixed;top:8px;right:8px"')
    site = Site({**CONT, "POST /posted": review, "POST /sent": THANKED}, {})

    async def person(srv, a):
        tab = await the_tab(srv, "() => !!document.querySelector('#r')")
        await tab.click("#s", no_wait_after=True)

    r = goes(srv, job_apply_home, site, "person", person)
    assert len(site.sent()) == 1 and (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.look_at, r.log)
    assert r.reason.startswith("You pressed"), r.reason


@pytest.mark.parametrize("box, filled, busy", [
    ("a1", False, False), ("a2", False, True), ("a1", True, True),  # (one the desk filled, till it had filled them all)
    ("unread", False, False)])  # (a menu's search box, gone since: the cursor is in none)
def test_a_key_heard_while_the_desk_fills_is_theirs_where_it_put_nothing(box, filled, busy):
    class Tab:
        frames = ()

    hands = browser_hands.Hands(Tab())
    hands.filled = time.monotonic() if filled else 0.0
    time.sleep(0.02)
    hands._heard({"payload": json.dumps({"kind": "keydown", "box": box})})
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(hands.desk_done({"a1"}))
    finally:
        loop.close()
    assert hands.busy(5) is busy and hands.done


def test_the_desks_press_never_lands_over_something_they_just_did():
    """What was heard is over as the desk's press lands; an act since the desk last asked takes it back."""
    class Tab:
        pass

    hands = browser_hands.Hands(Tab())
    press = {"payload": json.dumps({"kind": "click", "id": "a7", "words": "Continue", "page": ["1 /a", ["Step 1"]]})}
    hands._heard(press)
    hands.asked = time.monotonic()
    assert hands.desk_presses() and not hands.buttons
    hands.asked = time.monotonic()
    time.sleep(0.02)
    hands._heard(press)
    assert not hands.desk_presses() and hands.pressed("a7", "")
    hands.here = [("1 /a", ("Step 1", "Section 2"))]  # (the page has drawn more since)
    assert hands.pressed_here("", "Continue")
    hands.here = [("1 /a", ("Step 2", "phone"))]  # (another step, in its place)
    assert not hands.pressed_here("a7", "Continue")


def test_a_press_of_the_desks_that_was_never_heard_leaves_the_persons_next():
    class Tab:
        pass

    hands = browser_hands.Hands(Tab())
    own_click(hands.tab, "Continue", "a7")
    hands._heard({"payload": json.dumps({"kind": "click", "id": "", "words": "Submit Application"})})
    assert hands.pressed("", "Submit Application")
    hands._heard({"payload": json.dumps({"kind": "click", "id": "a7", "words": "Continue"})})
    assert not hands.pressed("a7", "Continue")


@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("button", ["Continue", "Submit Application"])
@pytest.mark.parametrize("ends", ["the desk killed", "the browser closed"])
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_their_press_is_kept_the_moment_its_heard(srv, job_apply_home, monkeypatch, who, ends, button):
    """The person presses the button that sends it, and the desk ends, or its browser is closed, before it has read the
    page after it: nothing fills that application again by itself, and its card asks whether it went in."""
    monkeypatch.setattr(pipeline, "AGAIN_AFTER", 1)
    site = Site({"/apply/1": page().replace("Submit Application", button), "POST /sent": THANKED}, {"/sent": 3})
    one = srv.add_job(url=f"{site.at}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a, begun = sending(srv, job_apply_home).applier, []

    async def go():
        await srv.browser.page()
        a.start()
        try:
            r = a.enqueue(one, submit=True, by=who)
            tab = await as_its_filled(srv)
            begun.append(json.loads(pipeline.queue_path().read_text(encoding="utf-8"))["jobs"][0])
            await tab.click("#s", no_wait_after=True)
            await until(lambda: site.sent(), about=state(r))
            await asyncio.sleep(0.2)
            kept = pipeline.queue_path().read_text(encoding="utf-8")
            if ends == "the desk killed":
                a.keep_queue = False
                return kept
            await srv.browser._ctx.close()
            await until(lambda: r.status not in ("queued", "running") and r.job_id not in a._slots, timeout=60,
                        about=state(r))
            assert not r.again_at and not a.tasks and (r.status, r.need) == ("needs_you", "check_submit"), r.reason
            assert f"You pressed \u201c{button}\u201d yourself" in r.reason, r.reason
            return pipeline.queue_path().read_text(encoding="utf-8")
        finally:
            await a.stop()

    try:
        kept = run(go())
    finally:
        site.server.shutdown()
    pipeline.queue_path().write_text(kept, encoding="utf-8")
    for _ in range(2):  # (whatever the button reads, its card says that they pressed it; and at the next start too)
        after = next_start(srv)
        assert not after.tasks and (after.runs[one].need, after.runs[one].reason) == ("check_submit",
                                                                                      pipeline.RESTART_YOURS)
        after._save_queue()
    assert len(site.sent()) == 1
    assert begun[0]["state"] == "under_way" and "submit" not in begun[0]  # (before any press of theirs, too)


@needs_browser
@pytest.mark.real_waits
def test_their_press_of_a_step_says_nothing_once_the_next_one_shows(srv, job_apply_home):
    """The person presses the first step's Continue themselves: once the desk is at the second, a restart may fill the
    application again, as nothing of it went in."""
    first = page().replace("Submit Application", "Continue").replace("/sent", "/posted")
    second = page('<label for="em">Email *</label><input id="em" name="em" type="email" required>').replace(
        "Apply: Field Service Engineer", "How to reach you")
    site, seen = Site({"/apply/1": first, "POST /posted": second, "POST /sent": THANKED}, {}), []

    async def person(srv, a):
        r = next(iter(a.runs.values()))
        tab = await as_its_filled(srv)
        await tab.click("#s", no_wait_after=True)
        await until(lambda: a._their_send(r), about=state(r))
        seen.append(a._their_send(r))
        await the_tab(srv, "() => !!em.value")
        seen.append(a._their_send(r))
        seen.append("may_have_gone" in json.dumps(a._saved_queue()))

    r = goes(srv, job_apply_home, site, "autopilot", person)
    assert seen == ["Continue", "", False], (seen, r.log)
    assert r.status in ("ready", "submitted") and site.posts[0][0] == "/posted", (r.reason, r.log)

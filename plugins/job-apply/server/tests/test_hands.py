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
from test_autopilot import STEP, THANKED, _form, needs_browser, sending, state, step_two, until

from job_apply import browser_hands
from job_apply.browser_tabs import own_click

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


def goes(srv, home, site: Site, who: str, meanwhile=None):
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
    assert any("typing in the page, so I'm waiting" in line for line in r.log), r.log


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
    # (a plain form's page after it may be there before the desk is done looking: then it stops there, no step found)
    assert r.status == "needs_you" and r.need in ("check_submit", *(["stuck"] if how == "a form" else [])), r.reason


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

"""The person's own hands in a tab the desk may send from by itself: whether they are typing there, and whether they
pressed the button the desk is about to press: a step's (Applier._theirs_first), or the Submit (OwnPress)."""

from __future__ import annotations

import contextlib
import json
import time
from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from . import browser
from .browser_tabs import is_own_click, still_sending

HANDS_WORLD = "jobdesk-hands"  # the isolated world the listener is set in: the page's scripts reach nothing of it
# It hears the browser's own trusted key, press and click events (event.isTrusted, which no page script can make), and
# says that there was one: of a click, the button it was on as well (its data-ja-id and its words), and the page it was
# on (its address, headings and boxes' names); of a key or a press in a box to write in, which box (its data-ja-id, or
# "unread" for one the form reader doesn't know: an editor's, a web component's). Never which key, nor what a box holds.
# A form sent with Enter clicks its Submit, trusted too, so that is heard as a press of it. Its answer, as it's set: the
# box the cursor is in, and the page
HANDS_JS = """(() => {
  const writes = 'textarea, [contenteditable], [role="textbox"], input:not([type="radio"], [type="checkbox"], '
    + '[type="file"], [type="button"], [type="submit"], [type="image"], [type="reset"])';
  const box = (at) => {
    if (!(at instanceof Element)) return '';
    const b = at.closest(writes) || at.isContentEditable && at || document.designMode === 'on' && at
      || at.localName.includes('-') && !at.shadowRoot && at;  // (a web component that shows nothing of its inside)
    return b ? b.getAttribute('data-ja-id') || 'unread' : '';
  };
  const page = () => [performance.timeOrigin + ' ' + location.href,
    [...document.querySelectorAll('h1, h2, h3, [role="heading"], input:not([type="hidden"]), select, textarea')]
      .slice(0, 80).map((e) => (e.getAttribute('name') || e.id || e.innerText || '').trim().slice(0, 60))];
  let label = null;  // (a label drawn as a button, just clicked: its own click on its control is the same press)
  const said = (e) => {
    try {
      if (!e.isTrusted) return;
      const path = e.composedPath(), at = path[0], same = e.type === 'click' && label && label.control === at;
      if (e.type === 'click') label = null;
      if (same) return;
      const out = {kind: e.type, box: e.type === 'click' ? '' : box(at)};
      const b = e.type === 'click' && at instanceof Element
        && at.closest('button, input[type="submit"], input[type="button"], input[type="image"], [role="button"], a');
      if (b && !b.closest('[data-ja-day-nav]')) {  // (a calendar's "Next", as the desk picks a day, is no step's)
        out.id = b.getAttribute('data-ja-id') || '';
        out.on = path.map((n) => n instanceof Element && n.getAttribute('data-ja-id') || '').filter(Boolean);
        label = path.find((n) => n.localName === 'label' && n.control && n.control !== at) || null;
        out.words = (b.innerText || b.value || '').replace(/\\s+/g, ' ').trim().slice(0, 60);
        out.page = page();
      }
      __jaHand(JSON.stringify(out));
    } catch (_) { /* never the page's trouble */ }
  };
  if (!globalThis.__jaHands) {
    globalThis.__jaHands = true;
    for (const kind of ['keydown', 'pointerdown', 'touchstart', 'click']) window.addEventListener(kind, said, true);
  }
  let at = document.activeElement;
  while (at && at.shadowRoot && at.shadowRoot.activeElement) at = at.shadowRoot.activeElement;
  return {at: box(at), page: page()};
})()"""
UNREAD = "unread"


@dataclass(frozen=True)
class Pressed:
    """A button the person pressed: its data-ja-id and its words, when, and the page it was on (its document and
    address; its headings and its boxes' names)."""
    id: str
    words: str
    at: float
    doc: str = ""
    marks: tuple[str, ...] = ()

    def on(self, page: tuple[str, tuple[str, ...]]) -> bool:
        """Was it on this page, whatever it has drawn since? A step drawn in place of another holds other boxes."""
        doc, marks = page
        return self.doc == doc and (self.marks == marks or 2 * len(set(self.marks) & set(marks)) > len(
            set(self.marks)))


class Hands:
    """What the person did in a tab since `since` (time.monotonic(): the desk's own last act there, as its presses are
    trusted events too)."""

    def __init__(self, tab: Any):
        self.tab, self.since = tab, time.monotonic()
        self.acts: deque[float] = deque(maxlen=200)  # (when each key or press was)
        self.buttons: deque[Pressed] = deque(maxlen=200)
        self.wrote: dict[str, float] = {}  # when a key or a press last was in each box, by its id (or UNREAD)
        self.at: set[str] = set()  # the boxes the cursor is in, by their ids, as last looked
        self.here: list[tuple[str, tuple[str, ...]]] = []  # and the page then, each frame of it
        self.filled = 0.0  # when the desk last put something in this page (0: it is at it): any box is theirs since
        self.done = False  # the desk has filled this page in, and has done nothing there since (desk_done)
        self.asked = 0.0  # when it was last asked whether they are at work there, before a press of the desk's own
        self.on: dict[str, Any] | None = None  # the application's page the desk filled last (pipeline)
        self.over: set[Pressed] = set()  # their presses on a page before that one: a step of the application followed
        self.told: Callable[[], object] = lambda: None  # called as a press of theirs on a button is heard
        self._sessions: list[Any] = []
        self._frames: list[Any] = []

    def afresh(self) -> None:
        """The desk itself pressed something there: what was heard until now says nothing of the person."""
        self.since = self.asked = time.monotonic()
        self.acts.clear()
        self.buttons.clear()
        self.over.clear()
        self.wrote.clear()

    def desk_presses(self) -> bool:
        """The desk's own press is about to land (browser.at_press). May it: have they done nothing there since it was
        asked? Then what was heard until now is over, and what's heard from here on is theirs, on whatever page the
        press leads to."""
        if self.acts and self.acts[-1] > self.asked:
            return False
        self.afresh()
        return True

    async def desk_done(self, ours: Collection[str] = ()) -> None:
        """The desk has filled the page in, and does nothing more there but look: from here on its keys and presses are
        the person's. Of those before, a press of a button the desk had none of was theirs too, and so was what was
        typed in a box it put nothing in (`ours`: the ids of those it did), or since it last put something in any."""
        await self.look()
        theirs = sorted(at for box, at in self.wrote.items()
                        if self.filled and at > self.filled
                        or box not in ours and (box != UNREAD or UNREAD in self.at))  # (a menu's search box is gone)
        self.since, self.done = time.monotonic(), True
        self.acts.clear()
        self.acts.extend(theirs)

    async def look(self) -> None:
        """The page as it is now (`here`), and the boxes the cursor is in (`at`)."""
        await self.reach()
        self.at.clear()
        self.here.clear()
        for session in self._sessions:
            with contextlib.suppress(Exception):
                await self._arm(session)

    async def reach(self) -> None:
        """The frames the page has drawn since are listened to as well."""
        with contextlib.suppress(Exception):  # (a tab gone meanwhile)
            await self._each_frame()

    def pressed_here(self, button: str, words: str) -> list[Pressed]:
        """Their presses of that button on the page as last looked (look), never one of its name on a step before."""
        return [p for p in self._presses(button, words) if any(p.on(page) for page in self.here)]

    def answered(self, presses: Collection[Pressed]) -> None:
        """What those presses led to has been seen: they say nothing more."""
        self.buttons = deque((p for p in self.buttons if p not in presses), maxlen=200)

    def _heard(self, event: Any) -> None:
        with contextlib.suppress(Exception):
            said = json.loads(event["payload"])
            if is_own_click(self.tab, str(said["kind"]), str(said.get("words") or ""), str(said.get("id") or ""),
                            said.get("on") or ()):
                return
            self.acts.append(time.monotonic())
            if said.get("box"):
                self.wrote[str(said["box"])] = self.acts[-1]
            if "id" in said:
                doc, marks = said.get("page") or ("", [])
                self.buttons.append(Pressed(str(said["id"]), str(said["words"]), self.acts[-1], str(doc),
                                            tuple(str(m) for m in marks)))
                self.told()

    async def next_page(self) -> None:
        """The desk begins to fill the page shown: a press of theirs on a page before it led to a step."""
        if self.buttons:
            await self.look()
            if self.here:
                self.over |= {p for p in self.buttons if not any(p.on(page) for page in self.here)}

    def busy(self, seconds: float, button: str = "", words: str = "") -> bool:
        """Did they type or press anything there, or press that button, in the last `seconds`?"""
        return time.monotonic() - max([*list(self.acts)[-1:], *(p.at for p in self._presses(button, words))],
                                      default=-1e9) < seconds

    def pressed(self, button: str, words: str, since: float = 0) -> bool:
        """Did they press that button (since then)?"""
        return any(p.at >= since for p in self._presses(button, words))

    def _presses(self, button: str, words: str) -> list[Pressed]:
        """Their presses of that button (by its id, or by its words where the site drew it again)."""
        return [p for p in self.buttons if bool(p.id) and p.id == button or bool(p.words) and p.words == words]

    def sending(self, button: str = "", words: str = "") -> bool:
        """Has the page something out, with no answer yet, that their own act there, or their press of that button, may
        have sent? What they did while the desk was still filling the page counts from then (desk_done keeps those
        acts, older than `since`; a second for the site's request to be noted before the key is)."""
        presses = [p.at for p in self._presses(button, words)]
        before = [at - 1 for at in self.acts if at < self.since]
        return still_sending(self.tab, min([self.since, *presses, *before]), sorted([*self.acts, *presses]))

    async def listen(self) -> None:
        """Hear them in the tab from now on, in each frame of it but a bot check's or a player's, and on the next page
        it goes on to. Where a frame can't be listened to, nothing they do in it is heard."""
        self.tab.__dict__.pop("_ja_own_clicks", None)  # (presses made before it listened are never heard)
        await self._each_frame()
        self.afresh()

    async def _each_frame(self) -> None:
        for frame in self.tab.frames:
            if frame in self._frames:
                continue
            main = frame is self.tab.main_frame
            if not main and (not frame.url or frame.url == "about:blank" or browser._MEDIA_FRAME.match(frame.url)
                             or browser._CAPTCHA_FRAME.match(frame.url)):
                continue
            self._frames.append(frame)
            with contextlib.suppress(Exception):  # (a frame with no process of its own is in its page's session)
                await self._in(self.tab if main else frame)

    async def _in(self, target: Any) -> None:
        session = await browser._bounded(self.tab.context.new_cdp_session(target), browser.TOUCH_WAIT)
        self._sessions.append(session)
        session.on("Runtime.bindingCalled", self._heard)
        send = self._sender(session)
        await send("Runtime.enable")
        await send("Runtime.addBinding", name="__jaHand", executionContextName=HANDS_WORLD)
        await send("Page.enable")
        await send("Page.addScriptToEvaluateOnNewDocument", source=HANDS_JS, worldName=HANDS_WORLD)
        await self._arm(session)

    @staticmethod
    def _sender(session: Any) -> Any:
        async def send(method: str, **params: Any) -> Any:
            return await browser._bounded(session.send(method, params), browser.TOUCH_WAIT)

        return send

    async def _arm(self, session: Any) -> None:
        """The listener in each frame of the page as it is now (once each); the box the cursor is in, and the page."""
        send = self._sender(session)
        nodes = [(await send("Page.getFrameTree"))["frameTree"]]
        while nodes:
            node = nodes.pop()
            nodes += node.get("childFrames") or []
            with contextlib.suppress(Exception):
                world = await send("Page.createIsolatedWorld", frameId=node["frame"]["id"], worldName=HANDS_WORLD)
                got = await send("Runtime.evaluate", expression=HANDS_JS, contextId=world["executionContextId"],
                                 returnByValue=True)
                now = got["result"]["value"]
                self.at |= {str(now["at"])} - {""}
                self.here.append((str(now["page"][0]), tuple(str(m) for m in now["page"][1])))

    async def let_go(self) -> None:
        for session in self._sessions:
            with contextlib.suppress(Exception):
                await browser._bounded(session.detach(), browser.TOUCH_WAIT)

"""The person's own hands in a tab the desk is about to send from by itself: whether they are typing there, and whether
they pressed its Submit themselves (pipeline_sending.OwnPress)."""

from __future__ import annotations

import contextlib
import json
import time
from collections import deque
from typing import Any

from . import browser
from .browser_tabs import still_sending

HANDS_WORLD = "jobdesk-hands"  # the isolated world the listener is set in: the page's scripts reach nothing of it
# It hears the browser's own trusted key, press and click events (event.isTrusted, which no page script can make), and
# says that there was one: of a click, the button it was on as well (its data-ja-id and its words). Never which key, nor
# anything of a box. A form sent with Enter clicks its Submit, trusted too, so that is heard as a press of it. Its
# answer, as it's set: the box the cursor is in, by its data-ja-id
HANDS_JS = """(() => {
  const said = (e) => {
    try {
      if (!e.isTrusted) return;
      const at = e.composedPath()[0], out = {kind: e.type};
      const b = e.type === 'click' && at instanceof Element
        && at.closest('button, input[type="submit"], input[type="button"], input[type="image"], [role="button"], a');
      if (b) {
        out.id = b.getAttribute('data-ja-id') || '';
        out.words = (b.innerText || b.value || '').replace(/\\s+/g, ' ').trim().slice(0, 60);
      }
      __jaHand(JSON.stringify(out));
    } catch (_) { /* never the page's trouble */ }
  };
  if (!globalThis.__jaHands) {
    globalThis.__jaHands = true;
    for (const kind of ['keydown', 'pointerdown', 'touchstart', 'click']) window.addEventListener(kind, said, true);
  }
  const at = document.activeElement;
  return at && at.matches('textarea, select, input, [contenteditable]') && at.getAttribute('data-ja-id') || '';
})()"""


class Hands:
    """What the person did in a tab since `since` (time.monotonic(): the desk's own last act there, as its presses are
    trusted events too)."""

    def __init__(self, tab: Any):
        self.tab, self.since = tab, time.monotonic()
        self.acts: deque[float] = deque(maxlen=200)  # (when each key or press was)
        self.buttons: deque[tuple[str, str, float]] = deque(maxlen=200)  # (each pressed: its id, its words and when)
        self.at: set[str] = set()  # the boxes the cursor was in as the desk was done there, by their ids
        self.steps = 0  # (the steps the desk had pressed on in this pass, as it last began on a page: pipeline)
        self._sessions: list[Any] = []
        self._frames: list[Any] = []

    def afresh(self) -> None:
        """The desk itself pressed something there: what was heard until now says nothing of the person."""
        self.since = time.monotonic()
        self.acts.clear()
        self.buttons.clear()

    async def desk_done(self) -> None:
        """The desk has filled the page in, and does nothing more there but look: from here on its keys and presses are
        the person's. A press of the page's Submit was theirs before too, as the desk makes none while it fills."""
        await self._each_frame()
        self.at.clear()
        for session in self._sessions:
            with contextlib.suppress(Exception):
                await self._arm(session)
        self.since = time.monotonic()
        self.acts.clear()

    def acted(self) -> None:
        """The person was at work there just before the listening began."""
        self.acts.append(time.monotonic())

    def _heard(self, event: Any) -> None:
        with contextlib.suppress(Exception):
            said = json.loads(event["payload"])
            trial = getattr(self.tab, "_ja_trial", {})  # (the desk trying its press: no page hears it)
            if trial.get(said["kind"]) == str(said.get("id") or ""):
                del trial[said["kind"]]
                return
            self.acts.append(time.monotonic())
            if "id" in said:
                self.buttons.append((str(said["id"]), str(said["words"]), self.acts[-1]))

    def busy(self, seconds: float, button: str = "", words: str = "") -> bool:
        """Did they type or press anything there, or press that button, in the last `seconds`?"""
        return time.monotonic() - max([*list(self.acts)[-1:], *self._presses(button, words)], default=-1e9) < seconds

    def pressed(self, button: str, words: str) -> bool:
        """Did they press that button?"""
        return bool(self._presses(button, words))

    def _presses(self, button: str, words: str) -> list[float]:
        """When they pressed that button (by its id, or by its words where the site drew it again)."""
        return [at for i, w, at in self.buttons if bool(i) and i == button or bool(w) and w == words]

    def sending(self, button: str = "", words: str = "") -> bool:
        """Has the page something out, with no answer yet, that their own act there, or their press of that button, may
        have sent?"""
        presses = self._presses(button, words)
        return still_sending(self.tab, min([self.since, *presses]), sorted([*self.acts, *presses]))

    async def listen(self) -> None:
        """Hear them in the tab from now on, in each frame of it but a bot check's or a player's, and on the next page
        it goes on to. Where a frame can't be listened to, nothing they do in it is heard."""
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
        """The listener in each frame of the page as it is now (once each), and the boxes the cursor is in."""
        send = self._sender(session)
        nodes = [(await send("Page.getFrameTree"))["frameTree"]]
        while nodes:
            node = nodes.pop()
            nodes += node.get("childFrames") or []
            with contextlib.suppress(Exception):
                world = await send("Page.createIsolatedWorld", frameId=node["frame"]["id"], worldName=HANDS_WORLD)
                got = await send("Runtime.evaluate", expression=HANDS_JS, contextId=world["executionContextId"],
                                 returnByValue=True)
                self.at |= {str(got["result"].get("value") or "")} - {""}

    async def let_go(self) -> None:
        for session in self._sessions:
            with contextlib.suppress(Exception):
                await browser._bounded(session.detach(), browser.TOUCH_WAIT)

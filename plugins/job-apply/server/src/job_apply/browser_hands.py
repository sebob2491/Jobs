"""The person's own hands in a tab the desk is about to send from by itself: whether they are typing there, and whether
they pressed its Submit themselves (pipeline_sending.OwnPress)."""

from __future__ import annotations

import contextlib
import json
import time
from collections import deque
from typing import Any, AsyncIterator

from . import browser
from .browser_tabs import still_sending

HANDS_WORLD = "jobdesk-hands"  # the isolated world the listener is set in: the page's scripts reach nothing of it
# It hears the browser's own trusted key, press and click events (event.isTrusted, which no page script can make), and
# says that there was one: of a click, the button it was on as well (its data-ja-id and its words). Never which key, nor
# anything of a box. A form sent with Enter clicks its Submit, trusted too, so that is heard as a press of it. Its
# answer, as it's set: the box the cursor is in, by its data-ja-id
HANDS_JS = """(() => {
  if (globalThis.__jaHands) return;
  globalThis.__jaHands = true;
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
  for (const kind of ['keydown', 'pointerdown', 'touchstart', 'click']) window.addEventListener(kind, said, true);
  const at = document.activeElement;
  return at && at.matches('textarea, select, input, [contenteditable]') && at.getAttribute('data-ja-id') || '';
})()"""


class Hands:
    """What the person did in a tab since `since` (time.monotonic(): the desk's own last act there, as its presses are
    trusted events too)."""

    def __init__(self, tab: Any):
        self.tab, self.since = tab, time.monotonic()
        self.acts: deque[float] = deque(maxlen=200)  # (when each key or press was)
        self.buttons: deque[tuple[str, str]] = deque(maxlen=50)  # (each button pressed, by its id and its words)
        self.at: set[str] = set()  # the boxes the cursor was in as the listening began, by their ids
        self._sessions: list[Any] = []

    def afresh(self) -> None:
        """The desk itself acted there: what was heard until now says nothing of the person."""
        self.since = time.monotonic()
        self.acts.clear()
        self.buttons.clear()

    def acted(self) -> None:
        """The person was at work there just before the listening began."""
        self.acts.append(time.monotonic())

    def _heard(self, event: Any) -> None:
        with contextlib.suppress(Exception):
            said = json.loads(event["payload"])
            trial = getattr(self.tab, "_ja_trial", {})  # (the desk trying its press, whose events reach no page's script)
            if trial.get(said["kind"]) == str(said.get("id") or ""):
                del trial[said["kind"]]
                return
            self.acts.append(time.monotonic())
            if "id" in said:
                self.buttons.append((str(said["id"]), str(said["words"])))

    def busy(self, seconds: float) -> bool:
        """Did they type or press anything there in the last `seconds`?"""
        return bool(self.acts) and time.monotonic() - self.acts[-1] < seconds

    def pressed(self, button: str, words: str) -> bool:
        """Did they press that button (by its id, or by its words where the site drew it again)?"""
        return any(bool(i) and i == button or bool(w) and w == words for i, w in self.buttons)

    def sending(self) -> bool:
        """Has the page something out, with no answer yet, that their own act there may have sent?"""
        return still_sending(self.tab, self.since, self.acts)

    async def listen(self) -> None:
        """Hear them in the tab from now on, in each frame of it but a bot check's or a player's, and on the next page
        it goes on to. Where a frame can't be listened to, nothing they do in it is heard."""
        for frame in self.tab.frames:
            main = frame is self.tab.main_frame
            if not main and (not frame.url or frame.url == "about:blank" or browser._MEDIA_FRAME.match(frame.url)
                             or browser._CAPTCHA_FRAME.match(frame.url)):
                continue
            with contextlib.suppress(Exception):  # (a frame with no process of its own is in its page's session)
                await self._in(self.tab if main else frame)
        self.afresh()

    async def _in(self, target: Any) -> None:
        session = await browser._bounded(self.tab.context.new_cdp_session(target), browser.TOUCH_WAIT)
        self._sessions.append(session)
        session.on("Runtime.bindingCalled", self._heard)

        async def send(method: str, **params: Any) -> Any:
            return await browser._bounded(session.send(method, params), browser.TOUCH_WAIT)

        await send("Runtime.enable")
        await send("Runtime.addBinding", name="__jaHand", executionContextName=HANDS_WORLD)
        await send("Page.enable")
        await send("Page.addScriptToEvaluateOnNewDocument", source=HANDS_JS, worldName=HANDS_WORLD)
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


@contextlib.asynccontextmanager
async def hearing(tab: Any) -> AsyncIterator[Hands | None]:
    """The person heard in `tab` meanwhile; None for no tab."""
    if tab is None:
        yield None
        return
    hands = Hands(tab)
    try:
        with contextlib.suppress(Exception):
            await hands.listen()
        yield hands
    finally:
        await hands.let_go()

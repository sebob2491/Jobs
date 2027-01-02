"""The browser's tabs, for BrowserSession (a mixin): the tab the tools act on, the tabs a click opens and the job
each one is for, and a tab closed, crashed, or gone with its browser."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import weakref
from typing import TYPE_CHECKING, Any, Callable, Collection, Iterable
from urllib.parse import unquote, urlsplit

from playwright.async_api import BrowserContext, Error as PlaywrightError, Frame, Page

from . import config
from .ats import shared_system

if TYPE_CHECKING:
    from .browser import _View


class TabsMixin:
    """BrowserSession's tabs."""

    if TYPE_CHECKING:  # (the session's own)
        _ctx: BrowserContext | None
        _openers: dict[Page, Page]
        closed_sent: list[tuple[float, weakref.WeakSet[Page], bool]]
        _frame_ids: dict[Frame, str]
        tab_jobs: dict[Page, int]
        may_send: dict[Page, tuple[str, str]]
        other_applies: dict[Page, set[tuple[str, str]]]
        _acts: dict[Page, int]
        _crashed: set[Page]
        keep_front: Callable[[], Page | None] | None
        _fronting: set[asyncio.Future]
        _page: Page | None
        strict_tabs: bool

        @property
        def _view(self) -> _View: ...

        @property
        def _lock(self) -> asyncio.Lock: ...

        def _views(self) -> list[_View]: ...

        async def _ensure_ctx(self) -> None: ...

    def _refront(self) -> None:
        """Bring the tab the person is at for the desk (keep_front) back in front: a tab a job filled meanwhile
        opened came up over it (a click's new tab, or a job's own)."""
        keep = self.keep_front() if self.keep_front is not None else None
        if keep is None or keep.is_closed():
            return

        async def front() -> None:
            with contextlib.suppress(Exception):
                await keep.bring_to_front()
        task = asyncio.ensure_future(front())
        self._fronting.add(task)
        task.add_done_callback(self._fronting.discard)

    def _watch(self, tab: Page) -> None:
        if not getattr(tab, "_ja_watched", False):
            tab._ja_watched = True  # type: ignore[attr-defined]
            tab.on("popup", lambda popup: self._on_popup(tab, popup))
            # (a page gone to is a new page: a tab found hung is read with the whole wait again)
            tab.on("framenavigated",
                   lambda frame: browser._HUNG_TABS.discard(tab) if frame == tab.main_frame else None)
            tab.on("close", lambda _: self._closed(tab))
            tab.on("crash", lambda _: self._crashed.add(tab))  # (kept once closed: it crashed first)
            tab.on("request", lambda request: _note_sent(tab, request))
            tab.on("requestfailed", lambda request: _note_failed(tab, request))
            tab.on("response", lambda response: _note_status(tab, response))

    def _closed(self, tab: Page) -> None:
        # (what was done in a tab is seen nowhere else once it's gone, Applier._as_left)
        line = self.lineage(tab)
        for t in line[1:]:
            t._ja_child_closed = time.monotonic()  # type: ignore[attr-defined]
        if went := [when for when, _, answer in _sent(tab) if answer != "refused"]:
            self.closed_sent.append((max(went), weakref.WeakSet(line),
                                     any(getattr(t, "_ja_desk_tab", False) for t in line)))
        opener = self._openers.pop(tab, None)
        self.tab_jobs.pop(tab, None)
        self.may_send.pop(tab, None)
        self.other_applies.pop(tab, None)
        for view in self._views():
            if tab is view.page and opener is not None and not opener.is_closed():
                view.page = opener  # a popup that closed itself (a sign-in window): back to its tab

    def _on_popup(self, opener: Page, popup: Page) -> None:
        # "Apply" buttons often open the application in a new tab: follow it, but only from
        # the tab being worked on. Tabs the person opens, and background reads, stay put.
        self._watch(popup)
        self._openers[popup] = opener
        # only while a click of ours may still be opening it (asml.com's Apply Now opens its tab
        # a few seconds on): a link the person opens (a privacy policy) doesn't take the tab over
        now, driven = time.monotonic(), False
        for view in self._views():  # (each view whose tab opened it: a job's own, filled at once with others)
            if opener is view.page:
                driven = driven or view.desk
                if now <= view.follow_until:
                    view.page = popup
        if driven:  # opened by a job the desk fills, over the tab the person may be at for another
            self._refront()

    def _forget(self, ctx: BrowserContext) -> None:
        """The person closed the browser window: open a fresh one next time it's needed."""
        if self._ctx is ctx:
            self._ctx = None
            for view in self._views():
                view.page = None
                view.fields.clear()
                view.actions.clear()
            self._openers.clear()
            self._frame_ids.clear()

    async def page(self) -> Page:
        await self._ensure_ctx()
        assert self._ctx is not None
        if self._page is None or self._page.is_closed():  # (a popup that closed itself is already back on its tab)
            if self.strict_tabs:
                raise browser.TabClosed("The tab this application was in has been closed.")
            else:
                live = [p for p in self._ctx.pages if not p.is_closed()]
                self._page = live[-1] if live else await self._ctx.new_page()
        browser._READING.set(self._page)
        self._acts[self._page] = self._acts.get(self._page, 0) + 1  # (the tools at work in it: Browser.acts)
        return self._page

    def sent_beside(self, tab: Page, at: float) -> bool:
        """Did a tab closed by now send something since `at` that may be about what `tab` shows: one of its line (what
        opened it, or was opened from there: a posting whose Apply opens the form in a new tab, pressed again), or one
        the person opened themselves?"""
        line = self.lineage(tab)
        return any(when >= at and (not desks or any(t in theirs for t in line))
                   for when, theirs, desks in self.closed_sent)

    async def _own_tab(self) -> Page:
        """A tab of the desk's own, told from one the person opens."""
        assert self._ctx is not None
        tab = await self._ctx.new_page()
        tab._ja_desk_tab = True  # type: ignore[attr-defined]
        return tab

    async def new_tab(self) -> Page:
        """Open a tab and make it the one the tools act on (the Job Desk gives each job its own)."""
        async with self._lock:
            await self._ensure_ctx()
            assert self._ctx is not None
            self._page = await self._own_tab()
            if self._view.desk:  # (a job's own tab, over the one the person may be at for another)
                self._refront()
            return self._page

    def use_tab(self, page: Page | None) -> bool:
        """Act on this tab from now on; False if it has been closed (or crashed)."""
        if page is None or self.lost(page) or self._ctx is None:
            return False
        self._page = page
        return True

    def stay_in(self, page: Page | None) -> bool:
        """Act on this tab, and follow no tab the site opens by itself from now on (the last click no longer counts as
        opening one): what's looked over there is what's pressed there. False if it has been closed (or crashed)."""
        self._view.follow_until = 0.0
        return self.use_tab(page)

    def lost(self, tab: Page) -> str:
        """Why nothing more can be done in a tab: "browser" (the browser it was in was closed, or
        crashed, and the tab with it), "closed", or "crashed" (Chrome's "Aw, Snap!": not even a
        reload brings the tab back to the tools). "" while it's there to use."""
        if tab.context is not self._ctx:
            return "browser"
        # a crashed tab that was closed since (by Chrome, or the desk) crashed first: that's what's said
        return "crashed" if tab in self._crashed else "closed" if tab.is_closed() else ""

    def lineage(self, tab: Page | None) -> list[Page]:
        """This tab and the tabs that opened it, nearest first: one job's tabs."""
        out: list[Page] = []
        while tab is not None and tab not in out:
            out.append(tab)
            tab = self._openers.get(tab)
        return out

    def job_tabs(self, job_id: int, tab: Page | None, others: list[Page]) -> list[Page]:
        """One job's tabs still open: its tab and the tabs that opened it (lineage), and every tab one of those opened
        in turn (a sign-in window, a policy page, a second window the site opened). Never a tab of `others` (another
        job's own tab), nor one Claude opened for another job (tab_jobs), nor one opened from either. A tab Claude
        opened for this job counts only as one of these: one it went on to use for something else stays."""
        own = set(self.lineage(tab))
        out: list[Page] = []
        for page in list(self._ctx.pages) if self._ctx is not None else []:
            for t in self.lineage(page):  # (the nearest of its openers that's anyone's says whose it is)
                if t in others or self.tab_jobs.get(t, job_id) != job_id:
                    break
                if t in own:
                    out.append(page)
                    break
        return [t for t in out if not t.is_closed()]

    def job_in(self, tab: Page | None) -> int | None:
        """The job this tab (or the tab that opened it) was opened for, if any."""
        return next((self.tab_jobs[t] for t in self.lineage(tab) if t in self.tab_jobs), None)

    def pages_open(self) -> list[str]:
        """The addresses of the tabs that hold a page: not a blank one, unless a job or another tab opened it (a window
        a site drew itself is at about:blank)."""
        if self._ctx is None:
            return []
        return [p.url for p in self._ctx.pages if not p.is_closed()
                and (p.url not in ("", "about:blank") and not p.url.startswith(("chrome://new", "edge://new"))
                     or len(self.lineage(p)) > 1 or self.job_in(p) is not None)]

    @property
    def current_tab(self) -> Page | None:
        return self._page if self._page is not None and not self._page.is_closed() else None

    async def tabs(self, switch_to: int | None = None) -> dict[str, Any]:
        async with self._lock:
            await self.page()
            assert self._ctx is not None
            pages = [p for p in self._ctx.pages if not p.is_closed()]
            if switch_to is not None:
                if not 0 <= switch_to < len(pages):
                    raise ValueError(f"No tab {switch_to}; there are {len(pages)}")
                self._page = pages[switch_to]
                await self._page.bring_to_front()
            out = []
            for i, p in enumerate(pages):
                try:
                    title = await browser._bounded(p.title(), 5)  # (a hung tab's title isn't waited on for ever)
                except (PlaywrightError, browser._Hung):
                    title = ""
                out.append({"index": i, "url": p.url, "title": title, "active": p is self._page})
            return {"tabs": out}


# browser.py's own names (its waits, page scripts, helpers and exceptions) are read from it as browser.<name> when a
# method runs: a test's patch of one (monkeypatch.setattr(browser, ...)) reaches the code here as it does browser.py's.
# Imported last: browser.py imports this module for BrowserSession's bases, and either may be imported first.
from . import browser  # noqa: E402


def _note_status(tab: Page, response: Any) -> None:
    """The HTTP status the tab's own page last came with (its main frame's document, not a picture's or a frame's):
    kept on the tab for doc_status. And when a call to the page's own site came back 429 (too many requests: Workday's,
    Oracle's and SuccessFactors' pages ask their servers from inside the page): kept for limited_at. Never a 403 there
    (often only "not signed in"), nor another site's. Each is kept with when it came (status_at, answered_at,
    loaded_since): an answer from before a pass is not one of that pass's."""
    for entry in _sent(tab):
        if entry[1] is response.request or entry[1] == response.request:
            entry[2] = "refused" if 400 <= response.status < 500 else "took"
    with contextlib.suppress(Exception):
        if response.request.is_navigation_request() and response.frame == tab.main_frame:
            tab._ja_status = response.status  # type: ignore[attr-defined]
            tab._ja_status_at = time.monotonic()  # type: ignore[attr-defined]
            docs = [*getattr(tab, "_ja_docs", ()), (time.monotonic(), response.url, response.status)]
            tab._ja_docs = docs[-_SENT_KEPT:]  # type: ignore[attr-defined]
        elif response.status == 429 and _same_site(response.url, tab.url):
            tab._ja_limited = time.monotonic()  # type: ignore[attr-defined]
        elif (response.status < 400 and response.request.resource_type in ("xhr", "fetch")
                and _same_site(response.url, tab.url)):
            tab._ja_answered = time.monotonic()  # type: ignore[attr-defined]


# What the page's site was sent lately, a tab's newest ones kept (_note_sent)
_SENT_KEPT = 30
# a request that never reached the site, in the browser's words
_NEVER_LEFT = re.compile(r"ERR_(?:NAME_NOT_RESOLVED|INTERNET_DISCONNECTED|CONNECTION_REFUSED|ADDRESS_UNREACHABLE|"
                         r"PROXY_CONNECTION_FAILED|BLOCKED_BY_CLIENT)")


def _sent(tab: Any) -> list[list[Any]]:
    """What the tab's page sent its site: [when, the request, how it was answered ("" while it isn't)] each."""
    kept = getattr(tab, "_ja_sent", None)
    if not isinstance(kept, list):
        kept = tab._ja_sent = []
    return kept


def _note_sent(tab: Page, request: Any) -> None:
    """Something sent to the page's own site or a job system (a form, or a call from inside the page that isn't a plain
    read), kept for sent_since. Another site's only where it takes a form or the person's email (an employer's own
    server elsewhere), never what counts visits there at every press; nor a beacon."""
    if request.method not in ("POST", "PUT", "PATCH") or request.resource_type in ("ping", "beacon"):
        return
    places = [tab.url]
    with contextlib.suppress(Exception):  # (a page's own form being sent has no frame yet)
        places.append(request.frame.url)
    if shared_system(request.url) or any(_same_site(request.url, place) for place in places) or _takes_a_form(request):
        kept = _sent(tab)
        kept.append([time.monotonic(), request, ""])
        del kept[:-_SENT_KEPT]


def _takes_a_form(request: Any) -> bool:
    """Does this request carry a form with its files, or the person's own email address, as an application does? A body
    that can't be read as text (a visit recorder's, compressed) and is no such form carries neither."""
    with contextlib.suppress(Exception):
        if "multipart/form-data" in str((request.headers or {}).get("content-type") or "").lower():
            return True
        said = unquote((request.post_data_buffer or b"").decode("utf-8")).casefold()
        if "@" in said:
            mine = str(config.Profile.load().get("personal.email") or "").strip().casefold()
            return "@" in mine and mine in said
    return False


def _note_failed(tab: Page, request: Any) -> None:
    """A request that had no answer: one that never left sent nothing; any other may have been taken all the same."""
    for entry in _sent(tab):
        if entry[1] is request or entry[1] == request:
            entry[2] = "refused" if _NEVER_LEFT.search(str(request.failure or "")) else "took"


def sent_since(tab: Any, at: float) -> str:
    """What came of what the tab's page sent its site since `at` (time.monotonic()): "waiting" while something has no
    answer yet, "took" where the site answered (an error of its own included: it may have taken it first), and "" where
    nothing was sent, or all of it was turned down (a 4xx) or never left."""
    said = [answer for when, _, answer in _sent(tab) if when >= at] if tab is not None else []
    return "waiting" if "" in said else "took" if "took" in said else ""


OWN_CLICK_HEARD = 12  # seconds within which a press of the desk's own is over (8, at most) and its events are heard


def own_click(tab: Any, words: str = "", button: str = "") -> None:
    """The desk is about to press a button there (its words, its id), or to try whether it may: that press's events,
    which may be heard only once it's over, are no act of the person's (browser_hands)."""
    expected = tab.__dict__.setdefault("_ja_own_clicks", {"pointerdown": [], "click": []})
    for coming in expected.values():
        coming.append((time.monotonic() + OWN_CLICK_HEARD, " ".join(words.split()).casefold(), button))


def is_own_click(tab: Any, kind: str, words: str = "", button: str = "", on: Collection[str] = ()) -> bool:
    """Is an event heard there one of a press the desk said it makes (each of its kinds, once a press)? Never a click on
    a button of other words than its own: one whose events never came leaves the person's press of the next page's.
    `on`: the ids of all it went through, where one button stands in another."""
    expected = tab.__dict__.get("_ja_own_clicks", {}).get(kind) or []
    expected[:] = [coming for coming in expected if coming[0] > time.monotonic()]
    said = words.casefold()
    for coming in expected:
        if button and coming[2] and button != coming[2] and coming[2] not in on:
            continue  # (another button, however alike its words: "Accept", then the person's "Accept and Submit")
        if not said or not coming[1] or said in coming[1] or coming[1] in said or button and button == coming[2]:
            expected.remove(coming)
            return True
    return False


# how soon after a key or a press of the person's something the page sends is taken for what it did, in seconds
_THEIR_ACTS = 10


def still_sending(tab: Any, since: float, acts: Iterable[float]) -> bool:
    """Is something the tab's page sent since `since` still without an answer that may be the application, sent by the
    person themselves: a form that takes the whole tab on, or whatever went right after a key or press of theirs
    (`acts`: when each was)? Never what a page sends of its own accord (a counter, a draft saved, a request it keeps
    open), nor what went before."""
    theirs = list(acts)
    return any(not answer and when >= since and (_takes_the_tab_on(tab, request)
                                                 or any(at - 1 <= when <= at + _THEIR_ACTS for at in theirs))
               for when, request, answer in _sent(tab))


def _takes_the_tab_on(tab: Any, request: Any) -> bool:
    if not request.is_navigation_request():
        return False
    try:
        return bool(request.frame == tab.main_frame)
    except Exception:  # (a page's own form being sent has no frame yet)
        return True


def _same_site(url: str, page_url: str) -> bool:
    """Is `url` on the page's own site (the same last two parts of its host name: careers.example.com and
    api.example.com)?"""
    def site(u: str) -> str:
        host = (urlsplit(u).hostname or "").lower()
        return ".".join(host.split(".")[-2:])
    mine = site(page_url)
    return bool(mine) and site(url) == mine


def limited_at(tab: Any) -> float:
    """When (time.monotonic()) a call the tab's page made to its own site last came back 429; 0 when none has."""
    at = getattr(tab, "_ja_limited", 0.0) if tab is not None else 0.0
    return at if isinstance(at, float) else 0.0


def status_at(tab: Any) -> float:
    """When (time.monotonic()) the document doc_status speaks of came; 0 where it isn't known."""
    at = getattr(tab, "_ja_status_at", 0.0) if tab is not None else 0.0
    return at if isinstance(at, float) else 0.0


def answered_at(tab: Any) -> float:
    """When (time.monotonic()) a call the tab's page made to its own site was last answered well; 0 when none has."""
    at = getattr(tab, "_ja_answered", 0.0) if tab is not None else 0.0
    return at if isinstance(at, float) else 0.0


def loaded_since(tab: Any, at: float) -> list[str]:
    """The addresses the tab's own document came from since `at` (time.monotonic()), a redirect's on the way too,
    each answered without an error."""
    docs = getattr(tab, "_ja_docs", None) if tab is not None else None
    return [url for came, url, status in docs if came >= at and status < 400] if isinstance(docs, list) else []


def doc_status(tab: Any) -> int:
    """The HTTP status of the page a tab shows, as its document came (403, 429: the site turned the browser away or
    limits it); 0 where it isn't known (no tab, a stand-in's, a page never loaded over the web)."""
    status = getattr(tab, "_ja_status", 0) if tab is not None else 0
    return status if isinstance(status, int) else 0

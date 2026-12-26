"""Practice mode's own lock on a send, in the browser itself (submit_mode: dry_run, or JOB_APPLY_NEVER_SUBMIT=1).

The desk never presses a button it knows sends an application, and refuses every Submit in practice mode. A page whose
last button reads as a step's gets past both (Michaels' Phenom form, whose last step's "Continue" sent the live check's
application: Dec 25 2026). So there, on Phenom's pages, a request that says it is the application's last step is stopped
before it leaves: its form's own post (/applySubmit), and what its newer form posts in its place (/widgets, the
"getWorkflowNextAction" or "executeWorkFlow" of the step), from that tab or any window it opens. With practice mode off
nothing is looked at: the browser has no interception at all."""

from __future__ import annotations

import contextlib
import logging
import re
import weakref
from typing import Any, Callable
from urllib.parse import unquote_plus, urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import BrowserContext, Page, Route

from . import config

# Where Phenom's forms post a step (never read elsewhere: the lock is put on Phenom's pages alone)
SENDS_TO = re.compile(r"^https?://[^?#]*/(?:applySubmit|widgets)\b", re.I)
# What the step's own words say of it: JSON, JSON in a JSON string, or a form's post
_LAST_STEP = re.compile(r"isLastStep\W{1,40}true\b", re.I)


def says_last_step(body: str) -> bool:
    """Does a request's body say that it is the application's last step?"""
    return bool(_LAST_STEP.search(body) or _LAST_STEP.search(unquote_plus(body)))


class LockMixin:
    """BrowserSession's part that keeps practice mode's send from leaving (its attributes are BrowserSession's)."""
    _locked: weakref.WeakKeyDictionary[BrowserContext, Callable[[Route], Any]]  # the browsers the lock is on
    on_send_refused: Callable[[Page, str], bool] | None  # (told of one refused in a tab: True where it's a job's)

    async def _lock_sends(self, page: Page) -> None:
        """Put the lock on the browser of a tab that shows one of Phenom's pages in practice mode (its every tab: a form
        may post into a new one), and take it off once that's off."""
        practice, its = config.Profile.load().settings.dry_run, page.context
        if practice == (its in self._locked):
            return
        try:
            if practice:
                self._locked[its] = handler = self._refuse_send(page)
                await its.route(SENDS_TO, handler)
            else:
                await its.unroute(SENDS_TO, self._locked.pop(its))
        except PlaywrightError:  # (closed meanwhile)
            self._locked.pop(its, None)

    def _refuse_send(self, first: Page) -> Callable[[Route], Any]:
        """The lock's handler; `first`: the tab it was put on for, whose job is told where a send's own isn't known."""
        its_first = weakref.ref(first)

        async def handler(route: Route) -> None:
            sent = route.request
            body = (sent.post_data_buffer or b"").decode("utf-8", "replace") if sent.method != "GET" else ""
            if not says_last_step(body) or not config.Profile.load().settings.dry_run:
                await route.fallback()
                return
            await route.abort("blockedbyclient")
            at = urlsplit(sent.url)
            where = f"{at.hostname}{at.path}"
            logging.getLogger(__name__).warning("practice mode: refused a send to %s", where)
            tabs = []
            with contextlib.suppress(PlaywrightError):  # (a window's first request, or a worker's, has no page yet)
                tabs = [tab := sent.frame.page, await tab.opener()]
            if self.on_send_refused is not None:
                any(tab is not None and self.on_send_refused(tab, where) for tab in (*tabs, its_first()))
        return handler

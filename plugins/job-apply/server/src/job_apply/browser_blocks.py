"""A section's numbered blocks (a job, a school), for BrowserSession (a mixin): its Add button pressed until it has
enough, in whichever frame holds it, and the blocks the desk's own Add drew."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from typing import TYPE_CHECKING, Any

from playwright.async_api import Error as PlaywrightError, Frame, Locator, Page, TimeoutError as PlaywrightTimeout

from . import tally
from .formjs import (ADDED_BLOCKS_JS, ADDED_ROW_JS, ADD_UNWATCH_JS, ADD_WATCH_JS, ENTRIES_JS, ENTRY_SECTIONS_JS,
                     ORACLE_ENTRIES_JS, ROWDEL_JS)


_JOB_CARDS = 'li[data-automation="panel-list-item"]:has([data-automation="work-experience-item"])'
_CARDS_JS = """cards => cards.map(li => {
  const box = (name) => li.querySelector(`[data-automation="${name}"]`);
  const value = (name) => (box(name) && box(name).value || '').trim();
  const shown = box('date-range-label'), editor = box('work-experience-item');
  return {company: value('company-textbox'), title: value('job-title-textbox'),
          month: value('from-month-dropdown'), year: value('from-year-textbox'),
          dates: (shown && shown.innerText || '').trim(), open: !!(editor && editor.offsetParent),
          visible: !!li.offsetParent};
})"""
_RANGE = re.compile(r"\s+(?:-|\u2013|\u2014|to)\s+")


def card_dates(shown: str) -> tuple[str, str]:
    """A card's "March 2021 - December 2026" as its two ends ("" for one it doesn't show)."""
    parts = _RANGE.split(shown.strip(), maxsplit=1)
    return parts[0], parts[1] if len(parts) == 2 else ""


def shows_end(shown: str) -> bool:
    """Do a card's dates end somewhere (a month or year after them, not "Present")?"""
    return bool(re.search(r"\b(?:19|20)\d\d\b", card_dates(shown)[1]))


# The press of a skill row's own delete (formjs's rowDelete), the person's word: looked at and pressed in one step in
# the page. `el` is the row's "Type" list. Nothing is pressed (false) where the row's name box no longer holds the words
# the card showed, its Type isn't empty, or the delete isn't plainly its own. Windows open already are marked, so one
# the press opens is told (NEW_WINDOW_JS)
ROW_DELETE_JS = r"""(el, [nameId, name]) => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  /*ROWDEL*/
  const box = el.getRootNode().querySelector(`[data-ja-id="${CSS.escape(nameId)}"]`);
  if (!box || [...clean(box.value)].slice(0, 80).join('') !== name || el.value !== '') return false;
  const del = rowDelete(el, box);
  if (!del) return false;
  for (const w of document.querySelectorAll(WINDOWS)) {
    if (w.getClientRects().length) w.setAttribute('data-ja-was-open', '');
  }
  del.click();
  return true;
}""".replace("/*ROWDEL*/", ROWDEL_JS)
_WINDOWS = '[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]'
ROW_DELETE_JS = ROW_DELETE_JS.replace("WINDOWS", "'" + _WINDOWS + "'")
# The words on the buttons of a window opened since that press, or null where none is
NEW_WINDOW_JS = r"""(windows) => {
  const open = [...document.querySelectorAll(windows)].filter((w) => w.getClientRects().length
    && getComputedStyle(w).visibility !== 'hidden' && !w.hasAttribute('data-ja-was-open'));
  return open.length ? [...open[0].querySelectorAll('button, [role="button"], input[type="button"]')]
    .map((b) => (b.innerText || b.value || '').replace(/\s+/g, ' ').trim()).filter(Boolean).slice(0, 4) : null;
}"""


class BlocksMixin:
    """BrowserSession's blocks."""

    if TYPE_CHECKING:  # (the session's own, and its tabs': browser_tabs)
        @property
        def adds_to_leave(self) -> dict[str, int | None]: ...

        @property
        def _lock(self) -> asyncio.Lock: ...

        async def page(self) -> Page: ...

        def _frame_prefix(self, frame: Frame, page: Page) -> str: ...

        def _locator(self, page: Page, element_id: str) -> Locator: ...

        async def _settle(self, page: Page, timeout: int = 6000) -> None: ...

    def _form_frames(self, page: Page) -> list[Frame]:
        """The page and the frames in it that may hold the application: never a bot check's, a player's or a blank
        one (the frames _extract reads)."""
        return [f for f in page.frames if not f.is_detached() and (f is page.main_frame or (
            bool(f.url) and f.url != "about:blank" and not browser._CAPTCHA_FRAME.match(f.url)
            and not browser._MEDIA_FRAME.match(f.url)))]

    async def form_documents(self) -> tuple[frozenset[str], str]:
        """The page as it was loaded, and each frame in it that may hold the form, by a mark left on its window (a page
        loaded again has another), and the words they show: what tells a form that started over from the same one."""
        page = await self.page()
        marks, words = set(), []
        for frame in self._form_frames(page):
            with contextlib.suppress(PlaywrightError, browser._Hung):  # (a frame that went away: not the form's)
                mark, said = await browser._bounded(frame.evaluate(
                    "() => [window.__jaLoaded = window.__jaLoaded || Math.random().toString(36).slice(2), "
                    "document.body ? document.body.innerText : '']"), 5)
                marks.add(mark)
                words.append(said)
        return frozenset(marks), "\n".join(words)

    async def _entries_frame(self, page: Page, kind_pattern: str) -> tuple[Frame, str, dict[str, Any]]:
        """The frame holding the section's Add button, its id prefix, and its entries as read: the page itself when it's
        there, else the application drawn inside a frame on the careers page (iCIMS's #icims_content_iframe, eleven
        employers on the lists: the desk looked for the button on the page around the frame, found none, and went on
        with one job and one school; the review of Oct 15). Among frames with an Add button, the one with the most
        numbered blocks of the kind, then the most boxes (the form's frame over a careers page whose own "Add" sits
        under a heading of the kind: the review of 0.3.186), then the page itself first. With no Add button anywhere,
        the same order over every frame."""
        read: list[tuple[Frame, str, dict[str, Any]]] = []
        for frame in self._form_frames(page):
            prefix = self._frame_prefix(frame, page)
            try:
                read.append((frame, prefix, await frame.evaluate(ENTRIES_JS, [kind_pattern, prefix])))
            except PlaywrightError:  # (a frame that refused, or navigated mid-read: not the form's)
                if frame is page.main_frame:
                    raise
        with_button = [r for r in read if r[2]["buttons"]]
        return max(with_button or read, key=lambda r: (r[2]["entries"], r[2].get("boxes", 0)))

    @tally.timed("fill")
    async def add_entries(self, kind_pattern: str, count: int) -> dict[str, Any]:
        """Click a section's Add button until it has `count` numbered entries, in the frame that holds it. A frame that
        goes away meanwhile (the careers page drew it again) ends the adding with what was done, as a page with no Add
        button would: never the job's failure (the review of 0.3.186)."""
        async with self._lock:
            page = await self.page()
            frame, prefix, state = await self._entries_frame(page, kind_pattern)
            framed = frame is not page.main_frame
            state = self._pressable(state)
            before, clicks, covered = state["entries"], 0, False
            schooling = "education" in kind_pattern
            added, nothing = 0, ""  # (presses that drew a row; where one that showed none stands)
            wrong: dict[str, bool] = {}  # where each button stands whose press drew another thing: taken out again?

            async def entries() -> dict[str, Any]:
                now = self._pressable(await frame.evaluate(ENTRIES_JS, [kind_pattern, prefix]))
                now["buttons"] = [b for b in now["buttons"] if b.get("where") not in wrong]
                return now

            # the block a press draws is marked as the desk's own (only such a block is ever deleted again: the review
            # of 0.3.173): watched from just before each press, and no longer after one that drew none
            async def watch(on: bool) -> None:
                with contextlib.suppress(PlaywrightError):
                    await (frame.evaluate(ADD_WATCH_JS, kind_pattern) if on
                           else frame.evaluate(ADD_UNWATCH_JS))

            try:
                # a page opened again draws the blocks saved earlier a moment after itself (Baker Tilly's and U.S.
                # Bank's Workday My Experience, run 52, Oct 13: none counted, one added, and the saved one came beside
                # it): looked for again a moment before any is added
                waited = int((time.monotonic() - since) * 1000) if (since := browser.page_read.get()) else 0
                while state["entries"] < count and state["buttons"] and waited < browser.SAVED_DRAW_WAIT:
                    step = min(500, browser.SAVED_DRAW_WAIT - waited)
                    await page.wait_for_timeout(step)
                    waited += step
                    state = await entries()
                before = state["entries"]
                while state["entries"] < count and clicks < count + 2:
                    if not state["buttons"]:
                        break
                    pressed = False
                    where = state["buttons"][-1].get("where", "")
                    named = bool(re.search(kind_pattern, state["buttons"][-1]["text"], re.I))
                    for attempt in range(1, browser.ADD_TRIES + 1):
                        button = frame.locator(browser._by_ja_id(state["buttons"][-1]["id"]))
                        try:
                            await watch(True)
                            await button.click(timeout=browser.ADD_PRESS_TIMEOUT)
                            pressed = True
                            break
                        except PlaywrightTimeout:
                            await watch(False)
                            # something drawn over it (Nikon's UKG Pro, live, Oct 2026: the error ended the whole
                            # application). A toast or a re-render clears in a moment (Workday's My Experience, note 32:
                            # "added 1 work block(s)", then the rest left off): the button is scrolled to the middle of
                            # the page and looked at again, the page given longer each time, then pressed again. A cover
                            # that stays is left as it is, as a press beneath a note or a dialog may not be its: never
                            # pressed through
                            covered = attempt == browser.ADD_TRIES
                            if covered:
                                break
                            if await browser._covered(button):
                                await page.wait_for_timeout(browser.ADD_COVER_WAIT * attempt)
                            state = await entries()
                            if state["entries"] >= count or not state["buttons"]:
                                break  # (the blocks came by themselves, or the button is gone: the loop's to say)
                    if covered:
                        break
                    if not pressed:
                        continue
                    clicks += 1
                    await page.wait_for_timeout(600)
                    new = await entries()
                    if new["entries"] <= state["entries"]:
                        await page.wait_for_timeout(1200)  # slow re-render; one more look
                        new = await entries()
                        if new["entries"] <= state["entries"]:
                            await watch(False)  # (it drew none: a block drawn from here on isn't its)
                            if not new.get("phenom"):
                                state = new
                                break
                            # no row counted: a box of the kind drawn all the same (labels this doesn't count) is
                            # left, and nothing more pressed; a row with none of the kind was the wrong button's, taken
                            # out again where that is sure
                            drawn = None
                            if new["own"] <= state["own"]:
                                drawn = await self._added_row(frame, prefix, schooling)
                            # (never a press of a button that names the kind, nor a row whose boxes can't be told)
                            if drawn is None or drawn["kind"] or named:
                                nothing, state = where, new
                                break
                            # (another Add of the section, where there is one, is tried at once)
                            wrong[where] = await self._take_out(page, frame, prefix, drawn, schooling)
                            state = await entries()
                            continue
                    added += 1
                    state = new
                # Workday draws a new block's heading first and its boxes a moment later: the page is read
                # next (autofill) once they're there, or the new block isn't filled
                waited = 0
                while clicks and state.get("empty") and waited < browser.BLOCK_DRAW_WAIT:
                    await page.wait_for_timeout(250)
                    waited += 250
                    state = await entries()
                if waited:
                    await self._settle(page, timeout=2000)  # the rest of their boxes
                    if framed:  # (the frame's own drawing: _settle watches the page around it)
                        with contextlib.suppress(PlaywrightError, browser._Hung):
                            quiet = [browser.SETTLE_QUIET, browser.SETTLE_QUIET_MOST]
                            await browser._bounded(frame.evaluate(browser.QUIET_JS, quiet), 5)
            except PlaywrightError:
                if not framed or not frame.is_detached():
                    raise
                pass  # (the frame is gone: what was done stands)
            finally:
                await watch(False)
            return {"before": before, "after": state["entries"], "clicks": clicks,
                    "add_button_found": bool(state["buttons"]) or clicks > 0,
                    **({"add_button_covered": True} if covered else {}),
                    **({"added": added} if state.get("phenom") else {}),
                    **({"left_alone": state["left"][-1]} if state.get("left") and not state["buttons"] and not clicks
                       and state["entries"] < count else {}),
                    **({"wrong": True, "removed": all(wrong.values()), "where": next(iter(wrong)),
                        "wrong_at": list(wrong)} if wrong else {}),
                    **({"drew_none": True, "where": nothing} if nothing else {})}

    async def entry_sections(self) -> list[dict[str, Any]]:
        """The page's sections that offer to add a job or a school by a button, as ENTRY_SECTIONS_JS reads them, its
        form's frames' too."""
        async with self._lock:
            page, found = await self.page(), list[dict[str, Any]]()
            for frame in self._form_frames(page):
                with contextlib.suppress(PlaywrightError, browser._Hung):
                    found += await browser._bounded(frame.evaluate(ENTRY_SECTIONS_JS), 5)
            return found

    async def oracle_sections(self) -> list[dict[str, Any]]:
        """The work and education sections of Oracle's profile step (ORACLE_ENTRIES_JS); [] on any other page."""
        async with self._lock:
            return await (await self.page()).evaluate(ORACLE_ENTRIES_JS, None)

    async def oracle_entry_form(self, kind: str) -> dict[str, Any] | None:
        """The form an Add of this kind ("work", "education") opened there, as it stands; None where there is none."""
        async with self._lock:
            return await (await self.page()).evaluate(ORACLE_ENTRIES_JS, kind)

    def _pressable(self, state: dict[str, Any]) -> dict[str, Any]:
        """A section's state without the Add buttons this application leaves alone (adds_to_leave: by where each
        stands; None never to be pressed, a number only until the page counts more rows than it did then). On Phenom's
        pages alone, whose buttons say where they stand."""
        leave = self.adds_to_leave
        state["buttons"] = [b for b in state["buttons"]
                            if b.get("where") not in leave
                            or (rows := leave[b["where"]]) is not None and state["entries"] > rows]
        return state

    async def _added_row(self, frame: Frame, prefix: str, schooling: bool) -> dict[str, Any] | None:
        """What the last press of Add drew, as ADDED_ROW_JS reads it, or None where it drew no box."""
        return await frame.evaluate(ADDED_ROW_JS, [prefix, schooling])

    async def _take_out(self, page: Page, frame: Frame, prefix: str, drawn: dict[str, Any], schooling: bool) -> bool:
        """The row a wrong press drew, taken out by its own Delete: only where every box in it is empty and one new
        Delete stands with them (ADDED_ROW_JS). True where its boxes are gone after."""
        if drawn["filled"] or not drawn["id"]:
            return False
        try:
            await frame.locator(browser._by_ja_id(drawn["id"])).click(timeout=browser.ADD_PRESS_TIMEOUT)
        except PlaywrightTimeout:
            return False
        await page.wait_for_timeout(600)
        return await self._added_row(frame, prefix, schooling) is None

    async def job_cards(self) -> list[dict[str, Any]]:
        """The jobs a page shows as saved cards, each with its editor in the page but closed (UKG Pro's, which makes
        them from the resume): each card's company, title and start as its editor holds them, the dates it shows, and
        whether an editor of the page's cards is open. Its frame and place in it, for end_job_card. Only cards the page
        shows: one on a step not drawn yet can't be edited."""
        async with self._lock:
            page = await self.page()
            cards: list[dict[str, Any]] = []
            for n, frame in enumerate(self._form_frames(page)):
                with contextlib.suppress(PlaywrightError):
                    cards.extend({**c, "frame": n, "at": i}
                                 for i, c in enumerate(await frame.locator(_JOB_CARDS).evaluate_all(_CARDS_JS))
                                 if c.pop("visible"))
            return cards

    async def end_open_job(self, month: str, year: str, title_box: str, title: str,
                           was: tuple[str, str, str] | None = None) -> bool | None:
        """Takes the end date off a job that stands open in its own boxes (UKG Pro's first step), by their ids: the To
        month set to its empty choice, the To year emptied, and the title box given `title` ("" leaves it). True once
        both end boxes are read back empty. None, and nothing written, where a box no longer shows what it did at the
        last look (`was`: the month, the year and the title): someone is at work in it."""
        async with self._lock:
            page = await self.page()
            wait = browser.CARD_EDIT_WAIT
            to_month, to_year = self._locator(page, month), self._locator(page, year)
            try:
                for box, had in zip((to_month, to_year, self._locator(page, title_box)), was or ()):
                    now = await box.evaluate("(el) => [el.value, el.selectedOptions?.[0]?.textContent || '']",
                                             timeout=wait)
                    if had.strip() not in [str(said).strip() for said in now]:
                        return None
                await to_month.select_option(value="", timeout=wait)
                await to_year.fill("", timeout=wait)
                await to_year.blur()  # (the site's record takes a box's words on its change)
                if title:
                    name = self._locator(page, title_box)
                    await name.fill(title, timeout=wait)
                    await name.blur()
                return not await to_month.input_value(timeout=wait) and not await to_year.input_value(timeout=wait)
            except PlaywrightError:
                return False

    async def end_job_card(self, card: dict[str, Any], title: str) -> bool:
        """Takes the end date off one saved job card (job_cards') with the card's own editor: its pencil, the To month
        set to its empty choice, the To year emptied, the title put right where it isn't `title` ("" leaves it), and
        the editor's own Save. True once the card shows no end. Anything else (no editor, a refusal) is cancelled with
        the editor's own Cancel, and the card left as it was. The card is found by its place in the list, so it is read
        again before its pencil, and its company and start again in the editor: a list drawn again in another order
        never has another job changed."""
        async with self._lock:
            page = await self.page()
            frames = self._form_frames(page)
            if card["frame"] >= len(frames):
                return False
            listed = frames[card["frame"]].locator(_JOB_CARDS)
            item = listed.nth(card["at"])
            job = ("company", "month", "year")
            editor = item.locator('[data-automation="work-experience-item"]')
            box = {name: item.locator(f'[data-automation="{name}"]')
                   for name in ("job-title-textbox", "to-month-dropdown", "to-year-textbox")}
            wait = browser.CARD_EDIT_WAIT

            def button(name: str, words: str) -> Any:
                # (drawn only while the editor is open, so no saved page holds them: the name UKG's other panels give
                # theirs, or else the card's own button that says just that)
                return item.locator(f'[data-automation="{name}"]').or_(
                    item.get_by_role("button", name=words, exact=True))

            try:
                now = await listed.evaluate_all(_CARDS_JS)
                if card["at"] >= len(now) or any(now[card["at"]][k] != card[k] for k in (*job, "dates")):
                    return False
                await item.locator('[data-automation="edit-button"]').click(timeout=wait)
                await box["to-year-textbox"].wait_for(state="visible", timeout=wait)
                for k, name in zip(job, ("company-textbox", "from-month-dropdown", "from-year-textbox"), strict=True):
                    if (await item.locator(f'[data-automation="{name}"]').input_value(timeout=wait)).strip() != card[k]:
                        raise PlaywrightError("the editor is another job's")  # (cancelled below, nothing changed)
                await box["to-month-dropdown"].select_option(value="", timeout=wait)
                await box["to-year-textbox"].fill("", timeout=wait)
                await box["to-year-textbox"].blur()  # (the card's record takes a box's words on its change)
                if title and await box["job-title-textbox"].input_value(timeout=wait) != title:
                    await box["job-title-textbox"].fill(title, timeout=wait)
                    await box["job-title-textbox"].blur()
                await button("save-button", "Save").click(timeout=wait)
                await editor.wait_for(state="hidden", timeout=wait)
            except PlaywrightError:
                pass  # (looked at below: an editor still open is cancelled)
            with contextlib.suppress(PlaywrightError):
                if await editor.is_visible():
                    await button("cancel-button", "Cancel").click(timeout=wait)
                    await editor.wait_for(state="hidden", timeout=wait)
                    return False
                # (found again by its job: the site may have moved the saved card)
                ends = [c["dates"] for c in await listed.evaluate_all(_CARDS_JS) if all(c[k] == card[k] for k in job)]
                return bool(ends) and not any(shows_end(end) for end in ends)
            return False

    async def take_out_row(self, type_id: str, name_id: str, name: str) -> bool:
        """Press the own delete of the skill row whose "Type" is `type_id` (ROW_DELETE_JS), only as long as its name
        box `name_id` still holds `name`. True when it was pressed."""
        async with self._lock:
            page = await self.page()
            with contextlib.suppress(PlaywrightError, KeyError):
                return bool(await self._locator(page, type_id).evaluate(ROW_DELETE_JS, [name_id, name]))
            return False

    async def new_window(self) -> list[str] | None:
        """The words on the buttons of a window opened over the form since that press, None where none is."""
        async with self._lock:
            page = await self.page()
            for frame in page.frames:
                with contextlib.suppress(PlaywrightError):
                    if (said := await frame.evaluate(NEW_WINDOW_JS, _WINDOWS)) is not None:
                        return [str(s) for s in said]
            return None

    async def added_blocks(self) -> list[str]:
        """The headings of the blocks the desk's own Add drew (add_entries marks them), as they read now, in the page
        or any frame of it: a block numbered again keeps its mark."""
        async with self._lock:
            page = await self.page()
            marks: list[str] = []
            for frame in self._form_frames(page):
                with contextlib.suppress(PlaywrightError):
                    marks.extend(await frame.evaluate(ADDED_BLOCKS_JS))
            return marks


# browser.py's own names (its waits, page scripts, helpers and exceptions) are read from it as browser.<name> when a
# method runs: a test's patch of one (monkeypatch.setattr(browser, ...)) reaches the code here as it does browser.py's.
# Imported last: browser.py imports this module for BrowserSession's bases, and either may be imported first.
from . import browser  # noqa: E402

"""Uploads, for BrowserSession (a mixin): a file sent through a site's own upload (its button, or its dialog's
Upload), and a file a page shows (kept, or never kept) read and deleted again."""

from __future__ import annotations

import asyncio
import contextlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from playwright.async_api import Error as PlaywrightError, Frame, Locator, Page, TimeoutError as PlaywrightTimeout

from .formjs import (EXTRACT_JS, FILED_JS, KEPT_DELETE_JS, KEPT_ROWS_JS, KEPT_STATE_JS, UNKEPT_DELETE_JS,
                     UNKEPT_FORGET_JS, UNKEPT_PRESSED_SHOWN_JS, UNKEPT_SHOWN_JS, UPLOAD_NOT_KEPT_JS, UPLOAD_STATE_JS)
from .review_check import _cut, _FILE_NAME, _is_own, _OTHER_FILE, _RESUME_BOX, beside_file


AGAIN = "again: the page was loaded since"  # an upload's result, where the desk had put the file in the page before


class NotShown(ValueError):
    """A file went into a site's own upload, and the page didn't then show it by its name."""


def _same_name(listed: str, name: str) -> bool:
    """Is a listed file this very one, as the site writes its name: in other letters, with other marks for its spaces,
    or its size after it ("RESUME.PDF (18 KB)"); never one with a number or a word put to it, which may be another."""
    def plain(said: str) -> str:
        end = _FILE_NAME.search(said)
        return re.sub(r"(?:%20|[\s_+-])+", " ", said[:end.end()] if end else said).strip().casefold()
    return plain(listed) == plain(name)


def _another_document(name: str) -> bool:
    """Does a file's name say it's another document than a resume ("cover-letter.pdf")?"""
    said = re.sub(r"[\W_]+", " ", name)
    return bool(_OTHER_FILE.search(said) or re.search(r"\b(?:cover|letter)\b", said, re.I)) \
        and not _RESUME_BOX.search(said)


class UploadsMixin:
    """BrowserSession's uploads."""

    if TYPE_CHECKING:  # (the session's own, and its tabs': browser_tabs)
        @property
        def _lock(self) -> asyncio.Lock: ...

        _files_in: dict[Page, list[str]]
        _files_listed: dict[Page, set[str]]
        _files_words: dict[Page, set[str]]
        _files_refused: dict[Page, dict[str, str]]
        _touch_marks: dict[Page, tuple[Any, str, dict[str, int]]]

        async def page(self) -> Page: ...

        def _frame_for(self, page: Page, element_id: str) -> Frame: ...

        def _locator(self, page: Page, element_id: str) -> Locator: ...

        def _frame_prefix(self, frame: Frame, page: Page) -> str: ...

        @staticmethod
        def _check_clickable(info: dict[str, Any], url: str = "", agreement: bool = False) -> None: ...

    def _file_in(self, tab: Page, fields: list[dict[str, Any]]) -> None:
        """The value of a resume box read from its heading (formjs's `listed`: the files named under it): the file that
        went in last, put there by the desk in this tab or by the person (their_files), where it's still listed. It is
        listed under its own name; under one with a number or a word put to it ("resume (1).pdf") only where that name
        wasn't there before it went in, as it may be an old one the site kept. Any other name there may be a line on how
        to name the file, or one kept from an earlier visit: the box is empty, and the desk's own goes in, once.
        A file the site says it refused (on the file's own row: beside_file) isn't in: the box is empty, with the site's
        words for the card (`refused`). With a file `given` through it already and not listed (the site says it in other
        words, or shows another file since), or listed among words that don't say it's in, the box holds one the desk
        can't tell (`which_file`: the file listed and the words, for the card): nothing goes in over it, and it's the
        person's to look at before Submit for me sends it."""
        known = self._files_words.get(tab) or set()
        for f in fields:
            if "listed" not in f:
                continue
            before = f.get("given")  # (None: nothing went in since the page was loaded)
            rows = [(name, *beside_file(w for w in words if w not in known))
                    for name, words in zip(f["listed"], f["listed_beside"])]
            last = (self._files_in.get(tab) or [""])[-1]
            new = [r for r in rows if r[0] not in (before or [])]
            mine = [r for r in rows if last and _same_name(r[0], last)] or [
                r for r in new if last and before is not None and _is_own(r[0], {last}, ())]
            refused = next((r[2] for r in mine if r[1] == "refused"), "") if mine else \
                new[0][2] if new and all(r[1] == "refused" for r in new) else ""
            # (words of a refusal that stand under the heading, by no file's name: whose they are isn't sure)
            near = next((w for w in f["listed_near"] if w not in known and beside_file([w])[0] == "refused"), "")
            f["value"] = ""
            if mine and not any(r[1] for r in mine) and not near:
                f["value"] = mine[0][0]
                # (and one the site kept, listed beside it under a name much like it)
                f["listed_too"] = [n for n in f["listed"] if (before is None or n in before)
                                   and not any(_same_name(n, name) for name in self._files_in[tab])
                                   and _is_own(n, set(self._files_in[tab]), ())]
            elif refused:
                f["refused"] = _cut(refused)
            elif mine or before is not None:
                shown = mine or new or rows or [("", "", "")]
                name, _, words = next((r for r in shown if r[1]), shown[0])
                f["value"], f["which_file"] = "uploaded", (_cut(name), _cut(words or near))
            if f["value"] and (why := (self._files_refused.get(tab) or {}).get(f["label"])):
                f["theirs_refused"] = why

    def files_listed(self, tab: Page, fields: list[dict[str, Any]]) -> None:
        """The files a page lists in its resume boxes now, for their_files to tell what's new there later; and until a
        file goes in, the words that stand there anyway ("PDF or Word, 2 MB at most"), which say nothing of one."""
        if boxes := [f for f in fields if "listed" in f]:
            self._files_listed[tab] = {n for f in boxes for n in f["listed"]}
            if not self._files_in.get(tab):
                self._files_words.setdefault(tab, set()).update(
                    w for f in boxes for w in [*f["listed_near"], *(w for words in f["listed_beside"] for w in words
                                                                    if beside_file([w])[0] != "refused")])

    async def _listed_now(self, tab: Page, field: dict[str, Any]) -> list[str]:
        """The files a resume box lists as one is about to go in, with those it did when the page was read: one the
        site drew since then was there before it too."""
        names = list(field["listed"])
        with contextlib.suppress(Exception):
            frame = self._frame_for(tab, field["id"])
            data = await browser._bounded(frame.evaluate(EXTRACT_JS, self._frame_prefix(frame, tab)))
            names += [n for f in data["fields"] if f["label"] == field["label"] for n in f.get("listed") or []]
        return list(dict.fromkeys(names))

    async def _mark_given(self, tab: Page, field: dict[str, Any], before: list[str]) -> None:
        """A file went in through this resume box, which listed the files `before` until then: said on the page's
        window, so it holds when the site draws the box again, and is gone when the page is loaded again."""
        with contextlib.suppress(KeyError, PlaywrightError):  # (its frame gone meanwhile)
            await self._frame_for(tab, field["id"]).evaluate(
                "([k, before]) => { const had = window.__jaFilesGiven || {}; "
                "window.__jaFilesGiven = {...had, [k]: [...new Set([...(had[k] || []), ...before])]}; }",
                [field["label"], before])

    async def their_files(self, tab: Page, fields: list[dict[str, Any]]) -> None:
        """At the person's Carry on, with a page they may have worked in since the desk last read it (`fields`, as peek
        reads them): a file listed in a resume box that wasn't there at the stop is one they added, and the box's value
        from here on, where they were heard choosing that very file in that box's own menu (mark_touches). Any other
        new one may be a file the site kept from an earlier visit and listed late: it's left where it is, never taken
        for theirs. Either way, and where they were heard putting a file there that the page doesn't name, or one that
        may be for this box, the desk's own never goes in over it; but it does in place of one the site refused, and
        that's said. A file put in elsewhere (another box's menu, "cover-letter.pdf") says nothing of this box."""
        if (had := self._files_listed.get(tab)) is None:
            return
        filed = await self._files_heard(tab)
        for f in fields:
            if "listed" not in f:
                continue
            here = [n for heading, names in filed if heading == f["label"] for n in names if not _another_document(n)]
            # (a cover letter, by its name, put in here is never the resume: held for the person to look at)
            unsure = [n for heading, names in filed for n in names
                      if (heading == f["label"] if _another_document(n) else heading is None)]
            other = [n for _, names in filed for n in names if n not in here and n not in unsure]
            known = self._files_words.get(tab) or set()
            refused = {n: said for n, words in zip(f["listed"], f["listed_beside"])
                       if (said := beside_file(w for w in words if w not in known))[0] == "refused"}
            new = [n for n in dict.fromkeys(f["listed"]) if n not in had and not any(_same_name(n, o) for o in other)]
            if here and (why := next((said for n, (_, said) in refused.items() if _same_name(n, here[-1])), "")):
                self._files_refused.setdefault(tab, {})[f["label"]] = _cut(why)
                here, new = [], [n for n in new if n not in refused]
            elif here:  # (the last they chose; under the site's own name for it, where it's the one new file there)
                self._files_refused.get(tab, {}).pop(f["label"], None)
                renamed = [n for n in new if _is_own(n, {here[-1]}, ())]
                self._files_in.setdefault(tab, []).append(
                    renamed[0] if len(renamed) == 1 and not any(_same_name(n, here[-1]) for n in new) else here[-1])
            if here or unsure or new:
                before = [n for n in f["listed"] if n not in here]
                await self._mark_given(tab, f, before)
                f["given"] = list(dict.fromkeys([*(f.get("given") or []), *before]))
        self.files_listed(tab, fields)
        self._file_in(tab, fields)

    async def _files_heard(self, tab: Page) -> list[tuple[str | None, list[str]]]:
        """The files the person put in since mark_touches (formjs's TOUCH_MARK_JS), on the page listened to or the one
        the tab was loaded to since (its world is made as it loads, and asked for by its name): each time, the heading
        of the button whose menu took them, or None where that isn't known, and their names; none where the tab wasn't
        listened to."""
        filed: list[tuple[str | None, list[str]]] = []
        if (mark := self._touch_marks.get(tab)) is not None:
            contexts = set(mark[2].values())
            with contextlib.suppress(Exception):
                world = await browser._bounded(mark[0].send("Page.createIsolatedWorld", {
                    "frameId": mark[1], "worldName": browser.TOUCH_WORLD}), browser.TOUCH_WAIT)
                contexts.add(int(world["executionContextId"]))
            for context in contexts:
                with contextlib.suppress(Exception):
                    got = await browser._bounded(mark[0].send("Runtime.evaluate", {
                        "expression": FILED_JS, "contextId": context, "returnByValue": True}), browser.TOUCH_WAIT)
                    for each in (got.get("result") or {}).get("value") or []:
                        heading = each.get("heading")
                        filed.append((None if heading is None else str(heading), [str(n) for n in each["names"]]))
        return filed

    async def upload_not_kept(self) -> str | None:
        """The name of a file the page shows as uploaded though its own upload fields stayed empty (EMD's Phenom,
        issue #112, note 28: the resume's name and a Delete link, with every hidden field it keeps the upload in
        empty, so its Next did nothing), or None: the page's hidden fields named for the resume, two or more, all
        empty, with a file sent into a file box of the page."""
        async with self._lock:
            page = await self.page()
            for frame in page.frames:
                try:
                    if name := await browser._bounded(frame.evaluate(UPLOAD_NOT_KEPT_JS)):
                        return str(name)
                except (PlaywrightError, browser._Hung):  # a frame that went away meanwhile, or hung
                    continue
            return None

    async def delete_unkept_upload(self, name: str) -> str:
        """Press the Delete beside a file the page shows as uploaded but never kept (upload_not_kept), for it to go
        up again: only the desk's own upload, and only a control that deletes (UNKEPT_DELETE_JS), past the same check
        as every press the desk makes. "deleted" when the page then shows the file's name no more (its upload boxes
        forget they were given it, so the next fill sends it again), "pressed" when it still does with its Delete
        (a site that asks first, say), "gone" when the Delete went but the name is still on the page (a note of it),
        "" when there was no such Delete to press."""
        pressed = None
        async with self._lock:
            page = await self.page()
            for frame in page.frames:
                try:
                    if not await frame.evaluate(UNKEPT_DELETE_JS, name):
                        continue
                    button = frame.locator('[data-ja-unkept="1"]').first
                    self._check_clickable(await button.evaluate(browser.ELEMENT_INFO_JS, timeout=3000), page.url)
                    await button.click(timeout=5000)
                except browser.SubmitBlocked:
                    return ""
                except (PlaywrightError, PlaywrightTimeout):
                    continue
                pressed = frame
                break
        if pressed is None:
            return ""
        for _ in range(12):  # (a site's delete takes a moment: waited on with the browser free for the desk's looks)
            await asyncio.sleep(0.5)
            async with self._lock:
                with contextlib.suppress(PlaywrightError):
                    if not await pressed.evaluate(UNKEPT_SHOWN_JS, name):
                        await pressed.evaluate(UNKEPT_FORGET_JS, name)
                        return "deleted"
        async with self._lock:
            with contextlib.suppress(PlaywrightError):
                if not await pressed.evaluate(UNKEPT_PRESSED_SHOWN_JS):
                    return "gone"
        return "pressed"

    async def kept_upload_state(self, box_id: str) -> str:
        """An upload box showing a file, before the file tailored for this job goes in place of one kept from before
        (Applier._replace_kept): "mine" where the desk sent a file into it itself, "other" where what it shows isn't in
        Workday's list of files (never touched), "" otherwise; "gone" with the box gone (KEPT_STATE_JS). "unread" where
        the box is there but didn't answer in three tries (a slow page, a loaded machine): never taken for a box gone,
        whose kept file would go to the employer unreplaced (the re-review of 0.3.209)."""
        for _ in range(3):
            async with self._lock:
                page = await self.page()
                try:
                    box = self._locator(page, box_id)
                    if not await box.count():
                        return "gone"
                    return str(await box.evaluate(KEPT_STATE_JS, timeout=3000) or "")
                except PlaywrightTimeout:
                    pass
                except (PlaywrightError, KeyError):
                    return "gone"
            await asyncio.sleep(0.5)
        return "unread"

    async def delete_kept_upload(self, box_id: str, name: str) -> str:
        """Press the Delete of a file an upload box shows as kept from before (Workday keeps an account's last resume in
        its "Resume/CV" upload), for the file tailored for this job to go in its place: only that file's own Delete in
        Workday's list (KEPT_DELETE_JS), past the same check as every press the desk makes. `name`: the file's name as
        the box shows it, "" where it shows only that a file is there. "deleted" once the list shows that file in fewer
        items than before (KEPT_ROWS_JS: never by its Delete alone going, as a list drawn again does, nor by its name
        gone from the page), "pressed" when it doesn't (a site that asks first, turned down), "" when there was no such
        Delete to press."""
        async with self._lock:
            page = await self.page()
            try:
                frame = self._frame_for(page, box_id)
                if not await self._locator(page, box_id).evaluate(KEPT_DELETE_JS, name, timeout=3000):
                    return ""
                before = int(await frame.evaluate(KEPT_ROWS_JS, name))
                button = frame.locator('[data-ja-kept-delete="1"]').first
                self._check_clickable(await button.evaluate(browser.ELEMENT_INFO_JS, timeout=3000), page.url)
                await button.click(timeout=5000)
            except (browser.SubmitBlocked, KeyError, PlaywrightError, PlaywrightTimeout):
                return ""
        for _ in range(12):  # (a site's delete takes a moment: waited on with the browser free for the desk's looks)
            await asyncio.sleep(0.5)
            async with self._lock:
                with contextlib.suppress(PlaywrightError):
                    if int(await frame.evaluate(KEPT_ROWS_JS, name)) < before:
                        return "deleted"
        return "pressed"

    async def upload_state(self, name: str) -> str:
        """Whether the page kept the file `name` sent into its resume box (UPLOAD_STATE_JS): "kept", "not kept", or
        "" when no resume box holds it."""
        async with self._lock:
            page = await self.page()
            states = []
            for frame in page.frames:
                with contextlib.suppress(PlaywrightError):
                    states.append(await frame.evaluate(UPLOAD_STATE_JS, name))
            return "kept" if "kept" in states else "not kept" if "not kept" in states else ""

    async def _send_dialog_upload(self, page: Page, box: Locator, path: Path) -> str:
        """A file box inside the site's own upload dialog takes the file only once the dialog's Upload is pressed
        (Amkor's SuccessFactors, the nightly of Oct 12: its "Upload Resume" dialog, open over the profile, kept the
        file in its box while the desk pressed Next, and the page said "Resume: field is required"). Only a dialog
        that's an upload's alone: no other box in it (an application drawn as a dialog is left as it is), its
        Upload or Attach pressed (its OK, Save or Done only where the dialog says it's an upload), through the
        same guard as every press. A dialog still open after is said in the result, not taken for a failure, and
        raises only where the press itself failed (so the next fill presses it again)."""
        dialog = box.locator("xpath=ancestor::*[@role='dialog' or @role='alertdialog' or self::dialog][1]")
        if not await dialog.count():
            return f"uploaded {path.name}"
        facts = await dialog.evaluate("""(d) => {
          const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
          const boxes = [...d.querySelectorAll('input, select, textarea')].filter((el) => el.type !== 'hidden' && shown(el));
          const named = [d.getAttribute('aria-label') || '', ...(d.getAttribute('aria-labelledby') || '').split(/\\s+/)
            .map((id) => (document.getElementById(id) || {}).textContent || ''),
            (d.querySelector('h1, h2, h3, h4, [role="heading"]') || {}).textContent || ''].join(' ');
          return {others: boxes.filter((el) => el.type !== 'file').length, files: boxes.filter((el) => el.type === 'file').length,
                  upload: /\\b(upload|attach|resume|cv|file|document)/i.test(named)};
        }""")  # noqa: E501
        if facts["others"] or facts["files"] > 1:
            return f"uploaded {path.name}"
        words = r"upload|attach|ok|save|done" if facts["upload"] else r"upload|attach"
        send = dialog.locator('button:visible, [role="button"]:visible').filter(
            has_text=re.compile(rf"^\s*({words})\s*$", re.I))
        if not await send.count():
            return f"uploaded {path.name}"
        self._check_clickable(await send.first.evaluate(browser.ELEMENT_INFO_JS, timeout=3000), page.url)
        pressed = (await send.first.inner_text()).strip()
        await send.first.click(timeout=3000)
        for _ in range(int(browser.UPLOAD_SHOWN_WAIT * 2)):
            with contextlib.suppress(PlaywrightError, PlaywrightTimeout):
                if not await dialog.is_visible(timeout=1000):
                    return f"uploaded {path.name} (its dialog's \u201c{pressed}\u201d pressed)"
            await page.wait_for_timeout(500)
        return f"uploaded {path.name} (its dialog's \u201c{pressed}\u201d pressed; the dialog is still open)"

    async def _upload_several(self, page: Page, box: Locator, paths: list[Path]) -> str:
        """Several files into one file box that takes several (`multiple`: Workday's questionnaire upload, given the
        transcripts and the certificates a box asks for together), all at once, as a person choosing them in the file
        dialog would. Once a page, as one file is (_fill_one's mark on the box, or every name shown on the page). Only
        a real file box that takes several, on the page itself: never a site's own upload button, which takes one file
        at a time, a box in a site's own upload dialog (whose Upload sends one: _send_dialog_upload), nor an iCIMS box
        that sends its form as a file is given (its "<name>_File" box, which keeps one file's name): those are the
        person's, and nothing is said to have gone up."""
        names = ", ".join(p.name for p in paths)
        if await box.evaluate("(el, ns) => el.__jaUploaded === ns.join(', ') || ns.every((n) => "
                              "(el.ownerDocument.body.innerText || '').includes(n))", [p.name for p in paths]):
            return "already uploaded on this page"
        if not await box.evaluate("el => el.tagName === 'INPUT' && el.type === 'file' && el.multiple "
                                  "&& !el.closest('[role=\"dialog\"], [role=\"alertdialog\"], dialog') "
                                  "&& !(el.id && el.id.endsWith('_File'))"):
            raise ValueError("this upload takes one file at a time; attach them in the desk's browser window")
        await box.set_input_files([str(p) for p in paths])
        with contextlib.suppress(PlaywrightError, PlaywrightTimeout):  # (a box drawn afresh at once is gone)
            await box.evaluate("(el, k) => { el.__jaUploaded = k; }", names, timeout=1500)
        return f"uploaded {names}"

    async def _upload_through(self, page: Page, button: Locator, path: Path) -> str:
        """A file given through the button that opens the site's own upload (the older SuccessFactors site's
        "Upload a Resume", which opens a dialog: APS's, the live check's plus probe Oct 11). Pressed, the file
        goes to the file chooser it opens, or to the file box its dialog shows (after the dialog's own Browse,
        where it has one), and that dialog's Upload (or OK) is pressed. Only what the press opened is touched:
        the dialogs and file boxes already on the page are marked first (a cookie banner's OK is never pressed,
        another upload's box never given this file). Said when its field doesn't then show the file."""
        dialogs = '[role="dialog"], [role="alertdialog"], dialog[open]'
        # (the dialogs on show, and the file boxes outside any dialog: one drawn hidden until it's
        # opened is the press's)
        await page.evaluate("""(sel) => {
          for (const d of document.querySelectorAll(sel)) if (d.getClientRects().length) d.setAttribute('data-ja-before', '');
          for (const b of document.querySelectorAll('input[type="file"]')) if (!b.closest(sel)) b.setAttribute('data-ja-before', '');
        }""", dialogs)  # noqa: E501
        try:
            async def chosen(press: Locator) -> bool:  # pressed: did a file chooser open, and take the file?
                try:
                    async with page.expect_file_chooser(timeout=browser.UPLOAD_CHOOSER_WAIT) as chooser:
                        await press.click(timeout=3000)
                    await (await chooser.value).set_files(str(path))
                    return True
                except PlaywrightTimeout:
                    return False

            took = await chosen(button)
            await page.wait_for_timeout(500)
            opened = page.locator(", ".join(f"{d}:not([data-ja-before]):visible" for d in dialogs.split(", "))).last
            dialog = opened if await opened.count() else None
            if not took:
                new_box = (dialog or page).locator('input[type="file"]:not([data-ja-before])')
                browse = dialog.locator('button:visible, [role="button"]:visible, a:visible').filter(
                    has_text=re.compile(r"^\s*(browse|choose (a )?file|select (a )?file|upload from (my )?(device|"
                                        r"computer)|from (my )?(device|computer))\b", re.I)) if dialog else None
                if browse is not None and await browse.count() and await chosen(browse.first):
                    pass
                elif await new_box.count():
                    await new_box.last.set_input_files(str(path))
                else:
                    raise ValueError("pressing it opened no way to choose a file; upload it in "
                                     "the desk's browser window")
                await page.wait_for_timeout(500)
            if dialog is not None and await dialog.count():  # the dialog it opened: its own Upload (or OK, Save, Done)
                confirm = dialog.locator('button:visible, [role="button"]:visible, '
                                         'input[type="submit"]:visible').filter(
                    has_text=re.compile(r"^\s*(upload|attach|ok|save|done)\s*$", re.I))
                if await confirm.count():
                    await confirm.first.click(timeout=3000)
        finally:
            with contextlib.suppress(PlaywrightError):
                await page.evaluate("() => document.querySelectorAll('[data-ja-before]').forEach("
                                    "(el) => el.removeAttribute('data-ja-before'))")
        # shown in its own field: its name, or the upload's tick (not another upload's)
        shown = """(el, k) => {
          const field = el.closest('.RCMFormField, [class*="attachmentField" i]') || el.parentElement.parentElement || el;
          return (field.innerText || '').includes(k)
            || [...field.querySelectorAll('[class*="attachSuccess" i]')].some((x) => x.getClientRects().length > 0);
        }"""  # noqa: E501
        for _ in range(int(browser.UPLOAD_SHOWN_WAIT * 2)):
            with contextlib.suppress(PlaywrightError, PlaywrightTimeout):
                if await button.evaluate(shown, path.name, timeout=2000):
                    return f"uploaded {path.name}"
            await page.wait_for_timeout(500)
        raise NotShown(f"the page didn't show {path.name} after its upload; check it in the desk's browser window")


# browser.py's own names (its waits, page scripts, helpers and exceptions) are read from it as browser.<name> when a
# method runs: a test's patch of one (monkeypatch.setattr(browser, ...)) reaches the code here as it does browser.py's.
# Imported last: browser.py imports this module for BrowserSession's bases, and either may be imported first.
from . import browser  # noqa: E402

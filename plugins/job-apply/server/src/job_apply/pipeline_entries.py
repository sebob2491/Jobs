"""The person's jobs and schools added to Oracle's profile step, for Applier (a mixin): a step of its application with
an "Add Experience" and an "Add Education" button, no box until one is pressed. One entry of the profile at a time: its
Add pressed once, the form that opens filled in from that entry alone, its own save pressed once every box holds what
the profile says, and the entry seen in the list before the next.

Only on Oracle's own candidate pages, told by the address and by the shape the buttons stand in (seen on onsemi's and
Station Casinos': tests/fixtures/live). The form an Add opens has not been seen: what is taken for it, its boxes and its
save are read for what they are, and anything else is the person's, with what was being added said on the card, or goes
on as a step with nothing added does (pipeline_sending's _entries_left). Nothing is ever pressed twice for one entry."""

from __future__ import annotations

import asyncio
import calendar
import re
from typing import TYPE_CHECKING, Any

from . import config, pipeline
from .autofill import (_date_part, _entry_attr, _entry_name, entry_dates, is_empty_value, norm, parse_month_year,
                       plan_autofill, profile_entries, still_held, unset_choice)
from .browser import SAVED_DRAW_WAIT
from .pipeline_filling import _all_shown
from .review_check import _shows

if TYPE_CHECKING:
    from .pipeline import Run

FORM_WAIT = 5.0  # seconds an Add is given to open its form
SAVE_WAIT = 8.0  # and a save to put the entry in the list
CLOSE_WAIT = 3.0  # and a form the person saved to go, as they press Carry on
_LISTS = {"work": ("work_history", "Work Experience"), "education": ("education_history", "Education")}
# An entry form's own save, whole: never a step's, nor the application's ("Save and Continue", "Submit")
_SAVES = re.compile(r"^(?:save|done|ok|add|(?:save|add) (?:entry|item|experience|work experience|employment|job|"
                    r"education|school))$", re.I)


def entry_key(kind: str, entry: dict[str, Any]) -> str:
    """One job or school of the profile, by what it says of itself."""
    names = (entry.get(k) for k in (("title", "company") if kind == "work" else ("school", "degree", "major")))
    return " | ".join([kind, *(norm(n) for n in names), norm(entry_dates(entry)[0])])


def entry_said(kind: str, entry: dict[str, Any]) -> str:
    if kind == "work":
        return f"your job {_entry_name(entry)}"
    return f"your school {str(entry.get('school') or '').strip() or 'with no name'}"


def _shown_in(kind: str, entry: dict[str, Any], words: str) -> bool:
    """Does the section's list name this entry: its title or its employer, or its school?"""
    said = f" {norm(words)} "
    names = [norm(entry.get(k)) for k in (("title", "company") if kind == "work" else ("school",))]
    return any(n and f" {n} " in said for n in names)


def _listed_month(f: dict[str, Any], list_key: str, entry: dict[str, Any]) -> str:
    """A date's month as the box's own list names it ("March" for the profile's 2021-03), or ""."""
    attr = _entry_attr(f, list_key)
    if attr not in ("start", "end") or _date_part(f) != "month" or attr == "end" and still_held(entry):
        return ""
    month, _ = parse_month_year(entry_dates(entry)[attr == "end"])
    named = [o for o in map(str, f.get("options") or []) if month and re.fullmatch(
        rf"0?{int(month)}|{calendar.month_name[int(month)]}|{calendar.month_abbr[int(month)]}", o.strip(), re.I)]
    return named[0] if len(named) == 1 else ""


class EntriesMixin:
    """Applier's adding of jobs and schools on Oracle's profile step."""

    if TYPE_CHECKING:  # (the applier's own)
        srv: Any

        def _log(self, run: Run, text: str) -> None: ...

        def _pause(self, run: Run, need: str, reason: str, questions: list[dict[str, Any]] | None = None,
                   seen: dict[str, Any] | None = None, *, code: str) -> None: ...

        async def _bring_forward(self, run: Run) -> None: ...

    async def _oracle_entries(self, run: Run, lap: pipeline._Lap) -> pipeline._Then:
        """The step's empty "Experience" and "Education" sections, each given the profile's entries. AGAIN once any went
        in (the page is another by then), STOP where one is the person's to finish, else ON: a section with something
        in it already (the site's reading of the resume, or the person's) is left as it is, and so is one whose Add
        did nothing."""
        url = str(lap.data.get("url") or "")
        if pipeline.detect_ats(url) != "oracle_hcm" or not pipeline.oracle_step(url):
            return pipeline._Then.ON
        prof, went = config.Profile.load(), {"work": 0, "education": 0}
        sections = await self.srv.browser.oracle_sections()
        if sections and not any(s["words"] or s["boxes"] for s in sections):
            await asyncio.sleep(SAVED_DRAW_WAIT / 1000)  # (entries the site kept are drawn a moment after the step)
            sections = await self.srv.browser.oracle_sections()
        for kind in [s["kind"] for s in sections]:
            if [s["kind"] for s in sections].count(kind) > 1:
                continue  # (two sections of a kind: which is which can't be told)
            entries = profile_entries(prof, _LISTS[kind][0])
            tried = [e for e in entries if entry_key(kind, e) in run.entries_tried]
            section = next(s for s in sections if s["kind"] == kind)
            if section["boxes"]:
                if not tried:
                    continue  # (a form the desk didn't open: read as the page's own boxes, as ever)
                waited = 0.0
                while section["boxes"] and waited < CLOSE_WAIT:  # (their save, or the site's, still on its way)
                    await asyncio.sleep(0.25)
                    waited += 0.25
                    section = next((s for s in await self.srv.browser.oracle_sections() if s["kind"] == kind), section)
                if section["boxes"]:
                    left = [e for e in tried if entry_key(kind, e) not in run.entries_in
                            and not _shown_in(kind, e, section["words"])]
                    return await self._entry_theirs(run, kind, (left or tried)[-1], "its form is still open there")
            if not tried and section["words"]:
                continue
            for entry in entries:
                key = entry_key(kind, entry)
                if key in run.entries_tried or kind in run.entries_off or run.status != "running":
                    continue
                if _all_shown([entry], section["words"]):
                    run.entries_in.add(key)  # (the person's own, added at a stop)
                    continue
                what = await self._add_entry(run, kind, entries.index(entry) + 1, entry, prof)
                if what:
                    return await self._entry_theirs(run, kind, entry, what)
                if key in run.entries_in:
                    went[kind] += 1
                section = next((s for s in await self.srv.browser.oracle_sections() if s["kind"] == kind), section)
        for kind, n in went.items():
            if n:
                thing = "job" if kind == "work" else "school"
                self._log(run, f"added {n} {thing}{'' if n == 1 else 's'} from your profile on this step")
        return pipeline._Then.AGAIN if any(went.values()) else pipeline._Then.ON

    async def _entry_theirs(self, run: Run, kind: str, entry: dict[str, Any], why: str) -> pipeline._Then:
        """One entry left to the person, by its name, with why."""
        await self._bring_forward(run)
        self._pause(run, "stuck", f"I was adding {entry_said(kind, entry)} to this application and left it to you: "
                    f"{why}. In the desk's browser window, finish it and save it there, or cancel it, then press Carry "
                    "on. I go on with the rest, and don't add this one again.", code="box_not_filled")
        return pipeline._Then.STOP

    async def _add_entry(self, run: Run, kind: str, number: int, entry: dict[str, Any], prof: config.Profile) -> str:
        """One entry: its Add pressed, its form filled in and saved. What's left for the person, in words, or "": it
        went in (Run.entries_in), or the press opened nothing at all (Run.entries_off: the section is left alone)."""
        browser, key = self.srv.browser, entry_key(kind, entry)
        await self.srv.inspect_form(include_dropdown_options=False)  # (the buttons' ids, as the page stands)
        before = next((s for s in await browser.oracle_sections() if s["kind"] == kind), None)
        if before is None or not before["add"] or before["boxes"]:
            run.entries_off.add(kind)
            return ""
        run.entries_tried.add(key)  # (before the press: whatever comes of it, never pressed again for this one)
        run.did("pressed", f"Add ({kind})")
        try:
            pressed = await self.srv.click(before["add"])
        except pipeline.ChallengeOver:  # (not pressed: the check is theirs first)
            run.entries_tried.discard(key)
            raise
        except Exception:
            run.entries_off.add(kind)
            return ""
        form, waited = None, 0.0
        while pressed.get("clicked") and waited < FORM_WAIT:
            form = await browser.oracle_entry_form(kind)
            if form is not None:
                break
            await asyncio.sleep(0.25)
            waited += 0.25
        if form is None:
            run.entries_off.add(kind)
            after = next((s for s in await browser.oracle_sections() if s["kind"] == kind), None)
            if after is None or after["elsewhere"] != before["elsewhere"]:
                return "its Add button opened something the desk doesn't know"
            return ""
        wrong = await self._fill_entry(kind, number, entry, prof)
        if wrong:
            return wrong
        form = await browser.oracle_entry_form(kind)
        saves = [b for b in (form or {}).get("buttons") or [] if _SAVES.match(" ".join(b["text"].split()))]
        if len(saves) != 1:
            return "it's filled in, and the desk can't tell which button saves it"
        try:
            saved = await self.srv.click(saves[0]["id"])
        except pipeline.ChallengeOver:
            raise
        except Exception:
            return "it's filled in, and its save couldn't be pressed"
        if not saved.get("clicked"):
            return "it's filled in, and its save is yours to press"
        waited, said = 0.0, ""
        while waited < SAVE_WAIT:
            await asyncio.sleep(0.25)
            waited += 0.25
            now = next((s for s in await browser.oracle_sections() if s["kind"] == kind), None)
            form = await browser.oracle_entry_form(kind)
            said = (form or {}).get("errors") or said
            if form is None and now is not None and _shown_in(kind, entry, now["words"]):
                run.entries_in.add(key)
                return ""
        if form is not None:
            return "the site didn't save it" + (f" (it says “{said[:120]}”)" if said else "")
        return "the desk saved it, and can't see it in the list there"

    async def _fill_entry(self, kind: str, number: int, entry: dict[str, Any], prof: config.Profile) -> str:
        """The open form's boxes filled in from this one entry; what keeps it from being saved, in words, or ""."""
        list_key, title = _LISTS[kind]
        put: dict[str, Any] = {}
        refused: list[str] = []
        empty: set[str] = set()  # left empty on purpose: the end of a job still held
        first: dict[str, Any] = {}  # what each box showed as it was drawn
        boxes: list[dict[str, Any]] = []
        for _ in range(3):  # (an answer may draw more boxes: those too)
            data = await self.srv.inspect_form(include_dropdown_options=True)
            form = await self.srv.browser.oracle_entry_form(kind)
            if form is None:
                return "its form went away while the desk was filling it in"
            boxes = [{**f, "section": f"{title} {number}"} for f in data.get("fields") or []
                     if str(f.get("id")) in form["boxes"]]
            attrs = {_entry_attr(f, list_key) for f in boxes}
            if not first and ("school" not in attrs if kind == "education" else not attrs & {"company", "title"}):
                return "its Add button opened something the desk doesn't know"
            new = [f for f in boxes if str(f["id"]) not in first]
            first.update({str(f["id"]): f.get("value") for f in new})
            if not new:
                break
            plan = plan_autofill(new, prof, None, may_decline=False)
            mine = [f for f in plan["to_fill"] if str(f.get("rule") or "").startswith(f"{list_key}[{number}]")]
            mine += [{"id": f["id"], "value": month, "rule": f"{list_key}[{number}].month"} for f in new
                     if not any(p["id"] == f["id"] for p in mine) and (month := _listed_month(f, list_key, entry))]
            empty |= {str(i) for i in plan.get("skipped") or []}
            put.update({str(f["id"]): f["value"] for f in mine})
            results = await self.srv.browser.fill([
                {"id": f["id"], "value": f["value"], "names": str(f["rule"]).endswith((".company", ".school")),
                 "major": str(entry.get("major") or "") if str(f["rule"]).endswith(".degree") else None}
                for f in mine]) if mine else []
            labels = {str(f["id"]): str(f.get("label") or "") for f in new}
            refused += [labels.get(str(r["id"]), "") for r in results if not r.get("ok")]
        wrong, changed = list(refused), []
        for f in boxes:
            fid, label, value = str(f["id"]), " ".join(str(f.get("label") or "a box").split()), f.get("value")
            attr = _entry_attr(f, list_key)
            bare = is_empty_value(value) or unset_choice(f)
            if f.get("disabled") or fid in empty and bare:
                continue
            held = attr == "end" and still_held(entry) or attr == "current"
            has = attr not in (None, "skip") and not held and not is_empty_value(
                dict(zip(("start", "end"), entry_dates(entry))).get(attr, entry.get(attr)))
            if f.get("kind") == "checkbox":
                if bool(value) != (put.get(fid) is True) and (value or fid in put):
                    changed.append(label)
                elif f.get("required") and not value and attr != "current":
                    wrong.append(label)
            elif bare:
                if f.get("required") or has or fid in put:
                    wrong.append(label)
            elif fid in put:
                if not _shows(f, value, put[fid]):
                    changed.append(label)
            elif f.get("kind") not in ("select", "listbox", "combobox") and value != first.get(fid) \
                    or held and attr == "end":
                changed.append(label)
            if f.get("error"):
                wrong.append(label)
        if wrong := list(dict.fromkeys(w for w in wrong if w)):
            names = ", ".join(f"“{w[:60]}”" for w in wrong[:4])
            return f"{names} need{'s' if len(wrong) == 1 else ''} an answer the desk couldn't put in"
        if changed:
            return f"“{changed[0][:60]}” shows something else than your profile says"
        return ""

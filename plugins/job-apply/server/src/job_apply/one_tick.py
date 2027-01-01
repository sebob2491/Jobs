"""One press that ticks an agreement that is the person's (the owner's yes of Dec 11): a job that stopped for one
required box, which gives up a right or takes texts or calls about the work, shows that box's own words whole on its
card, and "I have read this. Tick it for this job." ticks that one box in that one job (Applier's part: TickMixin).

Offered only where nothing is left open. What isn't sure (a link in the words, a second box, a word of a sign-up, a
signature on the page) leaves the card as it was. The words are read from the page when the card asks for them and again
at the press. They are never in the page's state, a log, a report or the history: of a press, the job's record of what
was agreed to (Run.agreed, for the live check's audit alone) holds them, and says that it was the person's."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
import time
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import pipeline
from .autofill import clean_label, is_empty_value, norm
from .browser_hands import Hands
from .never import FUTURE_ROLES, JOB_NEWS, _never_for_them
from .review_check import _RIGHTS, _SENT_TO_THEM, agrees_to, box_agrees, might_sign, names_agreement, signs_away

if TYPE_CHECKING:
    from .pipeline import Run

IN_A_DOCUMENT = "Its words are in a document the desk can't show here."
CHANGED = "The page has changed since this was shown, so nothing was ticked."
NOT_OFFERED = "The desk can't offer this here any more, so nothing was ticked. Tick it yourself in the desk's browser."
AT_WORK = ("You were at work in the page, so nothing was ticked. Press it again once you are done there.")
NOT_TAKEN = "The page didn't take the tick. Tick it yourself in the desk's browser window, then press Carry on."
ONCE = "The desk is ticking it already."
STOP_GONE = "That job has gone on since this was shown, so nothing was ticked."
HELD_SAYS = ("You had the desk tick an agreement in this application, so Submit is yours to press: check the page, "
             "then press Submit.")
TEXTS = "texts or calls"
WORDS_MOST = 60_000  # (an agreement longer than this isn't shown cut short: it isn't offered)
WHOLE = 40  # the words of an agreement its box only names ("I agree to the agreement above"), at the least
READ_WAIT = 8.0  # seconds a read of the tab may take
HEADING = 120  # characters of a heading
AN_AGREEMENT = "the agreement on its page"  # (one with no heading of its own: its words are never in the log)
PASS_ENDS = 3.0  # seconds a press waits for the pass that stopped the job to end (its page being saved)

# A sign-up by any of its names, for which no tick is ever offered, whoever presses. "Promotion" alone is a word of any
# agreement about work ("hiring, promotion, discipline"): read only where something is sent (_signs_up)
_SIGN_UPS = frozenset({"signs up", "newsletter", "job alerts", JOB_NEWS, "talent community", "profile shown"})
_MARKETS = re.compile(r"\bmarketing\b|\bcampaigns?\b|\bpromotional\b", re.I)
_FOR_MORE = frozenset({"other roles", FUTURE_ROLES, "offers"})  # (texts about more than this application or the work)
_OF_THE_WORK = re.compile(r"\b(?:applications?|interviews?|hiring|onboarding|employment|schedul\w*|shifts?|"
                          r"recruit\w*|work)\b", re.I)
# Words that say there is more of it elsewhere, or that were cut
_ELSEWHERE = re.compile(
    r"\bpdf\b|\bhttps?://|\bwww\.|\b(?:click|tap|press|select|see|view|open|download|visit)\b[^.;\n]{0,40}"
    r"\b(?:here|links?|documents?|attach\w*|agreements?|polic(?:y|ies)|terms|website)\b|"
    r"\b(?:attached|enclosed|linked|accompanying) (?:\w+ ){0,4}?(?:agreements?|documents?|polic(?:y|ies)|terms|forms?)"
    r"\b|"
    r"\b(?:agreements?|documents?|polic(?:y|ies)|terms) (?:is |are )?(?:attached|enclosed|linked)\b|"
    r"\b(?:full|complete|entire) (?:text|copy|terms|version)\b|\bcop(?:y|ies) of (?:the|this|our) (?:\w+ ){0,4}?"
    r"(?:agreements?|documents?|polic(?:y|ies)|terms)\b[^.\n]{0,60}\b(?:available|found|posted|request)", re.I)
_AN_ADDRESS = re.compile(r"\s*(?:mailto|tel):", re.I)  # (a link that holds nothing to read)
_CUT = re.compile(r"(?:\u2026|\.\.\.)\s*(?:\[?(?:read|show|see|view)\b.{0,12})?$", re.I | re.M)
_A_WAY_IN = re.compile(r"\b(?:view|read|open|see|show|expand|more|full|download|print|agreement|terms|polic(?:y|ies)|"
                       r"notice|document|pdf|here)\b", re.I)
# A box that says what it takes in words that stand elsewhere: above it, or under a name
_NAMES_IT = re.compile(r"\b(?:above|foregoing|preceding|attached|agreements?|terms|conditions|polic(?:y|ies)|notice|"
                       r"documents?|provisions?)\b", re.I)
_BELOW = re.compile(r"\b(?:below|following|next page)\b", re.I)
_A_TAX_CREDIT = re.compile(r"\btax credits?\b|\bWOTC\b|\bform 8850\b|"
                           r"\btake (?:the |this |our |an )?assessment\b", re.I)
# The one choice of a group that takes it, and one that turns it down
_TAKES = re.compile(r"\W*(?:yes\W+)?(?:i\s+)?(?:(?:have\s+)?(?:read|understand|acknowledge)\s*(?:,|and|&)?\s*)*"
                    r"(?:agree|accept|consent)\W*", re.I)
_TURNS_DOWN = re.compile(r"\W*no\W*|\W*(?:no\W+)?(?:i\s+)?(?:(?:do|does)\s+not\s+|don['\u2019]t\s+|dis)?"
                         r"(?:agree|accept|consent|decline|refuse|opt out)\W*", re.I)


# The words a box answers to, in the order the page has them: each block of the form (or the window) that holds the box,
# with what stands among them: another box, a button, a link, a frame, a picture, something folded shut. Only reads the
# page. null where the box is gone, or stands in a web component, whose place on the page can't be told
AROUND_JS = r"""(el) => {
  const all = !el || !(el instanceof Element);
  if (!all && el.getRootNode() !== document) return null;
  const root = all ? document.body : el.closest('[role="dialog"], [role="alertdialog"], dialog, [aria-modal="true"]')
    || el.closest('form') || el.closest('main, [role="main"]') || document.body;
  const BOX = 'input:not([type="hidden"]):not([type="button"]):not([type="submit"]):not([type="reset"])'
    + ':not([type="image"]), select, textarea, [contenteditable=""], [contenteditable="true"], [role="checkbox"], '
    + '[role="radio"], [role="switch"], [role="textbox"], [role="combobox"], [role="listbox"]';
  const BUTTON = 'button, [role="button"], input[type="button"], input[type="submit"], input[type="image"], summary';
  const group = !all && (el.type === 'radio' && el.name
    ? [...document.querySelectorAll('input[type="radio"]')].filter((r) => r.name === el.name && r.form === el.form)
    : el.matches('[role="radio"]') ? [...(el.closest('[role="radiogroup"]') || el).querySelectorAll('[role="radio"]')]
    : []);
  const mine = all ? [] : [el, ...group, ...[el, ...group].flatMap((e) => [...e.querySelectorAll(BOX)])];
  // (a drawn box whose real input is hidden inside it, or that stands in the box's own label, is the same box)
  const isMine = (n) => mine.includes(n) || mine.some((m) => n.contains(m) && n.matches('[role]'))
    || n.closest('label') && mine.some((m) => m.labels && [...m.labels].includes(n.closest('label')));
  const out = [];
  let line = '';
  const flush = () => { const t = line.replace(/\s+/g, ' ').trim(); if (t) out.push({text: t}); line = ''; };
  const put = (o) => { flush(); out.push(o); };
  const words = (n) => (n.textContent || '').replace(/\s+/g, ' ').trim();
  const drawn = (n) => n.checkVisibility ? n.checkVisibility({visibilityProperty: true}) : !!n.getClientRects().length;
  const walk = (n) => {
    if (n.nodeType === 3) { line += n.textContent; return; }
    if (n.nodeType !== 1 && n.nodeType !== 11) return;
    if (n.nodeType === 1) {
      const tag = n.localName;
      if (['script', 'style', 'noscript', 'template', 'option', 'svg'].includes(tag)) return;
      if (tag === 'br') { flush(); return; }
      if (n !== root && (n.matches('nav, aside, [role="navigation"], [role="banner"], [role="contentinfo"]')
          || root === document.body && n.matches('header, footer') && !n.closest('main, article, form'))) return;
      if (n.matches(BOX)) {
        if (isMine(n)) { put({mine: true}); return; }
        if (!drawn(n) && !(n.labels && [...n.labels].some(drawn))) return;
        if (n.localName === 'textarea' && (n.readOnly || n.disabled) && n.value.trim()) {
          for (const t of n.value.split('\n')) put({text: t.replace(/\s+/g, ' ').trim()});
          return;
        }
        put({box: true});
        return;
      }
      const style = getComputedStyle(n);
      if (style.display === 'none' || style.visibility === 'hidden') {
        // (an error not shown yet is a few words; more of them are something the person can't see)
        if (style.display === 'none' || ![...n.querySelectorAll('*')].some(drawn)) {
          if (words(n).split(' ').length > 11) put({folded: true});
          return;
        }
      }
      if (tag === 'details' && !n.open) put({folded: true});
      if (n.matches(BUTTON)) { put({button: (n.innerText || n.value || n.getAttribute('aria-label') || '').trim()});
        if (tag !== 'summary') return; }
      if (['iframe', 'frame'].includes(tag)) {
        const r = n.getBoundingClientRect();
        if (r.width > 2 && r.height > 2) put({frame: [...document.querySelectorAll('iframe, frame')].indexOf(n)});
        return;
      }
      const r = n.getBoundingClientRect();
      if (['embed', 'object', 'canvas', 'video'].includes(tag)
          || tag === 'img' && r.width > 200 && r.height > 100
          || tag.includes('-') && !n.shadowRoot && !n.childNodes.length && r.width > 2 && r.height > 2) {
        put({media: true});
        return;
      }
      if (n.matches('a[href], a[onclick], [role="link"]')) put({link: (n.getAttribute('href') || '').slice(0, 300)});
      if (tag === 'label' && !n.contains(el) && n.control && !mine.includes(n.control)) { put({other: true}); return; }
      const block = !/^(inline|contents)/.test(style.display);
      if (block) flush();
      const heads = n.matches('h1, h2, h3, h4, h5, h6, legend, [role="heading"]');
      const at = out.length;
      if (n.shadowRoot) for (const c of n.shadowRoot.childNodes) walk(c);
      for (const c of n.childNodes) walk(c);
      if (block || heads) flush();
      if (heads) for (const o of out.slice(at)) if (o.text) o.heading = true;
      return;
    }
    for (const c of n.childNodes) walk(c);
  };
  walk(root);
  flush();
  // (its own label as the page has it, whole: the form reader keeps the start of a long one)
  const said = (n) => n ? (n.innerText || '').replace(/\s+/g, ' ').trim() : '';
  const named = all ? [] : ['aria-labelledby', 'aria-describedby']
    .flatMap((a) => (el.getAttribute(a) || '').split(/\s+/)).filter(Boolean).map((id) => document.getElementById(id));
  const label = all ? '' : [...new Set([...(el.labels || []), ...named].map(said).filter(Boolean))].join(' ')
    || el.getAttribute('aria-label') || '';
  // (a link or a button in what names it, wherever that stands)
  const opens = all ? false : [...(el.labels || []), ...named].some((n) => n && n.querySelector('a[href], button'));
  return {items: out, label, opens};
}"""


@dataclass(frozen=True)
class Offer:
    """A box the person may have ticked for them, as the page has it now: its id, the value that takes it, and what the
    card shows (the agreement's heading and its words, whole). `agrees`: "waiver" or TEXTS."""
    box: dict[str, Any]
    value: Any
    heading: str
    words: str
    agrees: str

    @property
    def sha(self) -> str:
        """What the card's press sends back: another box, choice, heading or word is another one."""
        said = "\x1f".join([self.heading, self.words, str(self.box.get("kind")), str(self.value), self.agrees])
        return hashlib.sha256(said.encode("utf-8", "surrogatepass")).hexdigest()

    def shown(self) -> dict[str, Any]:
        return {"heading": self.heading, "words": self.words, "sha": self.sha}


def the_choice(box: dict[str, Any]) -> Any:
    """The value that ticks this box: True for a tick box, the one choice of a group that says it agrees (beside one
    that declines, or alone); None for any other, a plain Yes and No among them (what a Yes says is the question's)."""
    options = [str(o) for o in box.get("options") or []]
    if box.get("kind") == "checkbox":
        return True
    if box.get("kind") == "checkbox_group" and len(options) == 1:
        return options
    takes = [o for o in options if _TAKES.fullmatch(o)]
    if box.get("kind") == "radio_group" and len(takes) == 1 and len(options) <= 2 \
            and all(_TURNS_DOWN.fullmatch(o) for o in options if o != takes[0]):
        return takes[0]
    return None


def may_be_one(questions: Collection[dict[str, Any]]) -> bool:
    """Is a stop's card about one required box to tick alone, whose page is worth a look? (read_offer says the rest)"""
    asked = list(questions)
    return len(asked) == 1 and bool(asked[0].get("required")) and not asked[0].get("account") \
        and not asked[0].get("error") and the_choice(asked[0]) is not None


def _signs_up(words: str, agrees: str) -> bool:
    """Do these words, all of the box's, hold a sign-up of any kind: a newsletter, job alerts, a talent community, mail
    or texts for marketing? For texts or calls also anything past this application and the work itself."""
    if _never_for_them(words, only=_SIGN_UPS) or _MARKETS.search(words):
        return True
    if any(_SENT_TO_THEM.search(s) and _never_for_them(s, only={"marketing", "offers"})
           for s in re.split(r"(?<=[.;!?])\s+|\n", words)):
        return True
    return agrees == TEXTS and bool(_never_for_them(words, only=_FOR_MORE))


def _its_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The part of a page's blocks that is this box's: from the last other box above it (or its choices) to the next
    box, button or heading below it."""
    at = [i for i, o in enumerate(items) if o.get("mine")]
    if not at:
        return []
    start = max((i + 1 for i in range(at[0]) if items[i].get("box") or items[i].get("other")), default=0)
    end = next((i for i in range(at[-1] + 1, len(items)) if items[i].get("box") or items[i].get("other")
                or items[i].get("heading") or "button" in items[i] and not _A_WAY_IN.search(items[i]["button"])),
               len(items))
    return items[start:end]


def _not_whole(part: Iterable[dict[str, Any]], words: str, label: str, above: str) -> bool:
    """May there be more to what this box agrees to than these words: a link, a picture, a document or something folded
    shut among them, a button that opens more, words that send the reader elsewhere or stop short, or a box that only
    names its agreement, with next to none of it there?"""
    for o in part:
        if o.get("folded") or o.get("media") or o.get("unread") or "link" in o and not _AN_ADDRESS.match(o["link"]) \
                or "button" in o and _A_WAY_IN.search(o["button"]):
            return True
    if _ELSEWHERE.search(words) or _CUT.search(words) or len(words) > WORDS_MOST:
        return True
    return bool(not label or _NAMES_IT.search(label) or len(label.split()) < 8) and len(above.split()) < WHOLE


def _more_of_it(page: str, words: str, kinds: Collection[str]) -> bool:
    """Does the page hold a line of these kinds that isn't among a box's words: an agreement begun above another box, or
    another one? (Never a question: that is another box's.)"""
    shown = norm(words)
    return any(norm(s) not in shown for s in re.split(r"(?<=[.;!?])\s+|\n", page)
               if s.strip() and not s.rstrip(" *").endswith("?") and _never_for_them(s, only=kinds))


def judge(read: dict[str, Any] | None, data: dict[str, Any], text: str, apart: Collection[str],
          asked: dict[str, Any]) -> tuple[Offer | None, str]:
    """The box of a stop's one question (`asked`) on the page as it is now, and whether the person may have it ticked
    from its card: the offer and "", or None and why not: IN_A_DOCUMENT where that is all that is in the way, "" for
    the rest. `read`: AROUND_JS's blocks around it; `text`, `apart`: the page's words, as review_check reads them."""
    fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
    box = next((f for f in fields if str(f.get("id")) == str(asked.get("id"))), None)
    if read is None or box is None or data.get("challenge") or not text:
        return None, ""
    value = the_choice(box)
    if value is None or not box.get("required") or box.get("disabled") or not is_empty_value(box.get("value")) \
            or clean_label(box.get("label") or "") != clean_label(asked.get("label") or ""):
        return None, ""
    # (the only thing the page waits for; a signature anywhere on it is the person's, and stays so)
    if [str(f.get("id")) for f in pipeline._left_empty(data)] != [str(box["id"])] or _A_TAX_CREDIT.search(text) \
            or might_sign(fields) and signs_away(text, fields, apart, data.get("headings") or []):
        return None, ""
    part = _its_items(read["items"])
    if not part:  # (the box is drawn nowhere among them: its place can't be told)
        return None, ""
    lines = [o["text"] for o in part if o.get("text")]
    words, label = "\n".join(lines), " ".join(
        str(box["kind"] == "checkbox" and read.get("label") or box.get("label") or "").split())
    if label and norm(label) not in norm(words):
        words = f"{words}\n{label}".strip()
    above = re.sub(re.escape(norm(label)), " ", norm(words)) if label else norm(words)
    # what it agrees to, by its own words and those above it, as an answer on a card is read; and by the page's rule
    said = box_agrees(text, fields, {**box, "value": value}, apart)
    kind = agrees_to({**box, "label": label or box.get("label"), "about": words, "words_before": words}, value)
    if kind not in _RIGHTS and not (said and _never_for_them(said, only=_RIGHTS)):
        texts = _never_for_them(words, only={TEXTS}) and (kind == TEXTS or said or _never_for_them(label, only={TEXTS}))
        if not texts or not _OF_THE_WORK.search(words):
            # (or it names an agreement that stands in a document: said so, as the person can't read it here)
            named = names_agreement(label) and _never_for_them(label, only=_RIGHTS)
            return None, IN_A_DOCUMENT if named and not _signs_up(words, "waiver") else ""
        kind = TEXTS
    else:
        kind = "waiver"
    if _signs_up(words, kind):
        return None, ""
    if _BELOW.search(label):  # (what comes after a box is as often the next one's)
        return None, ""
    if read.get("opens") or _not_whole(part, words, label, above):
        return None, IN_A_DOCUMENT
    if said and not all(norm(s) in norm(words) for s in said.split(" \u2026 ")) \
            or _more_of_it("\n".join([text, *apart]), words, _RIGHTS if kind == "waiver" else {*_RIGHTS, TEXTS}):
        return None, ""  # (the page says more of it past another box: what is shown would not be all of it)
    headings = [o["text"] for o in part if o.get("heading")]
    heading = next((h for h in headings if names_agreement(h)), headings[-1] if headings else "")
    if len(heading) > HEADING:  # (words in the clothes of a heading: they stay among the words, and in no log)
        heading = ""
    if heading and words.startswith(f"{heading}\n"):
        words = words[len(heading):].strip()
    return Offer(box, value, heading, words, kind), ""


async def read_around(browser: Any, tab: Any, box: dict[str, Any]) -> dict[str, Any] | None:
    """AROUND_JS's blocks around a box of a tab, a frame's words in the place it stands among them: one that can't be
    read, or has a frame or a picture of its own, says so ("unread")."""
    first = f"{box['id']}.0" if box.get("kind") in ("radio_group", "checkbox_group") else str(box["id"])
    at = browser._locator(tab, first)
    read = await at.evaluate(AROUND_JS, timeout=3000)
    if read is None:
        return None
    items: list[dict[str, Any]] = []
    for o in read["items"]:
        if "frame" not in o:
            items.append(o)
            continue
        inside: list[dict[str, Any]] = [{"unread": True}]
        with contextlib.suppress(Exception):
            holder = browser._frame_for(tab, first)
            handle = await holder.evaluate_handle("(i) => document.querySelectorAll('iframe, frame')[i]", o["frame"])
            child = await handle.as_element().content_frame()
            if child is not None and "pdf" not in str(await child.evaluate("() => document.contentType")):
                got = await child.evaluate(AROUND_JS, None)
                if got["items"] and not any("frame" in i for i in got["items"]):
                    inside = got["items"]
        items += inside
    return {**read, "items": items}


class TickMixin:
    """Applier's part of it: what a stopped job's card may offer, and the press."""

    if TYPE_CHECKING:  # (the applier's own)
        srv: Any
        runs: dict[int, Run]
        standalone: bool
        updating: bool
        _correcting: set[int]
        _ticking: set[int]
        _slots: dict[int, asyncio.Task]

        def _log(self, run: Run, text: str) -> None: ...

        def _corrections_on(self) -> bool: ...

        def refuse_while_updating(self) -> None: ...

        def _hold_tools(self, job_id: int) -> tuple[Any, Any, Any]: ...

        def _give_back_tools(self, held: tuple[Any, Any, Any]) -> None: ...

        def resume(self, job_id: int) -> Run: ...

        async def hear(self, job_id: int) -> None: ...

        async def corrections(self, job_id: int) -> None: ...

    def _ticks_on(self) -> bool:
        """May a card offer it at all? On the person's own desk alone (inside Claude the page's key is in Claude's
        hands); never in practice mode, with JOB_APPLY_NEVER_SUBMIT=1, nor for the live check's test identity."""
        return self.standalone and self._corrections_on()

    def _may_offer(self, run: Run | None) -> bool:
        return (run is not None and run.status == "needs_you" and run.need == run.code == "questions"
                and may_be_one(run.questions) and run.page is not None and not self.srv.browser.lost(run.page)
                and not run.led_off and not run.maybe_sent and self._ticks_on())

    async def _offer(self, run: Run) -> tuple[Offer | None, str]:
        """The offer on a stopped job's tab as it is now (judge). Reads only, in a view of its own: nothing of what the
        tools last read there, nor how often they took the tab, changes."""
        if not self._may_offer(run):
            return None, ""
        try:
            return await asyncio.wait_for(self._read_offer(run), READ_WAIT)
        except Exception:  # (gone, or not read whole: not offered)
            logging.getLogger(__name__).debug("an agreement's words weren't read", exc_info=False)
            return None, ""

    async def _read_offer(self, run: Run) -> tuple[Offer | None, str]:
        browser, tab, asked = self.srv.browser, run.page, run.questions[0]
        with browser.desk_view():
            data = pipeline._rowed((await browser.peek(tab))[0])
            text = await browser._every_word(tab, pipeline.PAGE_WORDS)
            apart = await browser._parts_apart(tab)
            box = next((f for f in data.get("fields") or [] if str(f.get("id")) == str(asked.get("id"))), None)
            read = await read_around(browser, tab, box) if box is not None else None
        return judge(read, data, text if len(text) < pipeline.PAGE_WORDS else "", apart, asked)

    async def _keep_tick(self, run: Run) -> None:
        """As a job stops: whether its card offers the press ("here"), or says that the agreement's words are in a
        document ("document"). Only that: the card asks for the words when it is opened (agreement)."""
        if self._may_offer(run):
            stop = run.paused_at
            offer, why = await self._offer(run)
            run.tick = (stop, "here" if offer is not None else "document" if why else "")

    async def agreement(self, job_id: int) -> dict[str, Any]:
        """A stopped job's agreement for its card: its heading and words, whole, its `sha`, and the stop they're of; or
        why there is none to show."""
        run = self.runs.get(job_id)
        offer, why = await self._offer(run) if run is not None and job_id not in self._ticking else (None, "")
        if run is None or offer is None:
            return {"offer": None, "why": why or NOT_OFFERED}
        return {"offer": {**offer.shown(), "stop": run.paused_at}}

    async def tick_agreement(self, job_id: int, stop: Any, sha: Any) -> dict[str, Any]:
        """The person's press on the card of job `job_id`, stopped at `stop`, under the words whose Offer.sha is `sha`:
        that one box ticked, and the job carried on. {"ok": True}; or {"ok": False, "why"} with nothing ticked, and,
        where the page has changed, what it reads now ("offer")."""
        self.refuse_while_updating()
        run = self.runs.get(job_id)
        if job_id in self._ticking:
            return {"ok": False, "why": ONCE}
        if run is None or run.status != "needs_you" or isinstance(stop, bool) or stop != run.paused_at:
            return {"ok": False, "why": STOP_GONE}
        self._ticking.add(job_id)
        self._correcting.add(job_id)  # (never carried on by itself meanwhile: _pick_up_left)
        try:
            until = time.monotonic() + PASS_ENDS
            while job_id in self._slots and time.monotonic() < until:
                await asyncio.sleep(0.05)
            offer, why = await self._offer(run)
            if offer is None or offer.sha != sha:
                return self._not_ticked(run, offer, why)
            # (what they put in the page before this press is theirs, as at their Carry on)
            await self.hear(job_id)
            await self.corrections(job_id)
            self._correcting.add(job_id)
            said = await self._tick_it(run, stop, sha)
            if said is not None:
                return said
        finally:
            self._ticking.discard(job_id)
            self._correcting.discard(job_id)
        self.resume(job_id)
        return {"ok": True}

    def _not_ticked(self, run: Run, offer: Offer | None, why: str) -> dict[str, Any]:
        run.tick = (run.paused_at, "here" if offer is not None else "document" if why else "")
        return {"ok": False, "why": CHANGED if offer is not None else why or NOT_OFFERED,
                "offer": None if offer is None else {**offer.shown(), "stop": run.paused_at}}

    async def _tick_it(self, run: Run, stop: float, sha: str) -> dict[str, Any] | None:
        """The tick, with the person heard in the tab since it began: never while they are at work there. The page is
        read once more right before it. None once the page shows it ticked; else what the card says."""
        browser, tab = self.srv.browser, run.page
        hands = Hands(tab)
        try:
            await hands.listen()
            await asyncio.sleep(pipeline.HANDS_STILL)
            offer, why = await self._offer(run)
            if run.status != "needs_you" or run.paused_at != stop or self.updating:
                return {"ok": False, "why": STOP_GONE}
            if offer is None or offer.sha != sha:
                return self._not_ticked(run, offer, why)
            if hands.busy(pipeline.HANDS_STILL):
                return {"ok": False, "why": AT_WORK}
            with browser.desk_view(run.job_id):
                if not browser.use_tab(tab):
                    return {"ok": False, "why": NOT_OFFERED}
                run.did("picked", offer.heading or AN_AGREEMENT)
                held = self._hold_tools(run.job_id)  # (Claude's tools wait meanwhile)
                try:
                    out = await self.srv.fill_form([{"id": offer.box["id"], "value": offer.value}])
                    data = pipeline._rowed((await browser.peek(tab))[0])
                except Exception:
                    return {"ok": False, "why": NOT_TAKEN}
                finally:
                    self._give_back_tools(held)
        finally:
            await hands.let_go()
        now: dict[str, Any] = next((f for f in data.get("fields") or []
                                    if str(f.get("id")) == str(offer.box["id"])), {})
        if not all(r.get("ok") for r in out.get("results") or [{}]) or is_empty_value(now.get("value")):
            return {"ok": False, "why": NOT_TAKEN}
        # (theirs: nothing the look before a send holds as nobody's; and Submit is theirs to press from here on)
        place = pipeline._places_of(run, data).get(str(now["id"]), "")
        run.went_in.over.by_hand(place, now, sure=True, was=offer.box.get("value"))
        run.read_held = True
        named = f"\u201c{offer.heading}\u201d" if offer.heading else AN_AGREEMENT
        said = f"you read {named} and had the desk tick it"
        self._log(run, said)
        run.went_in.agree(said)
        run.keep_agreed("the person's press", offer.heading, "I have read this. Tick it for this job.", offer.words,
                        [] if offer.value is True else [str(v) for v in offer.value]
                        if isinstance(offer.value, list) else [str(offer.value)])
        return None

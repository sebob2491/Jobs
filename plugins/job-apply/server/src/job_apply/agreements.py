""""Agree to these same terms next time": the terms a person read on a job's card and asked the desk to agree to
again at the same employer's site, where every word of them is the same (docs/RULES.md, Notices and attestations).

agreements.json, in the person's job-apply folder, theirs alone. Each entry holds only:
  {"place": the employer's place (learned.place_key), "sha": sha256 of the box's label and all its terms' words,
   "employer": the employer's name as the tracker has it, "on": the day they agreed, "YYYY-MM-DD",
   "about": the box's label, cut short, to name it}
Never the terms' words. Only the person's own press on the card adds one (desk.Desk._take_answers)."""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import threading
from collections.abc import Collection
from typing import Any

from . import config
from . import review_check as rc
from .never import OTHER_JOB_TERMS
from .autofill import clean_label

FILE = "agreements.json"
MOST = 500
ABOUT = 80  # characters of a box's label kept to name its terms
TERMS_WORDS = 30  # fewer words than this beside the box's own are no terms read
LINE = 300  # characters of the line that held the choice back, said on the card
_KEYS = ("place", "sha", "employer", "on", "about")
_LOCK = threading.Lock()
# A name typed or drawn to sign (never "my electronic signature counts the same": there the tick is the signature)
_SIGN_BY_NAME = re.compile(
    r"\btyp(?:e|ed|ing) (?:in )?(?:your|my) (?:full |legal |full legal )?name\b|\bsign(?:ed|ing)? (?:here|below)\b|"
    r"\bsign(?:ed|ing)? (?:it |this )?by (?:typing|drawing|writing)\b|\bdraw\w* (?:your|my) signature\b|"
    r"\b(?:your|my) initials\b|\bsignature (?:line|box|pad|field|below)\b", re.I)
# What never.py's reading can miss in a long document, each held whoever is spoken of: arbitration by another name, a
# release, a typed name that signs, pay taken back, texts, marketing, details sold or shared, inventions signed over
_ALSO_HELD = re.compile("|".join((
    r"\barbitrat", r"\bneutral (?:decision[- ]maker|third party)\b", r"\bprivate (?:dispute|forum|judge)\b",
    r"\bfinal and binding\b|\bbinding (?:decision|resolution)\b",
    r"\b(?:not|never|instead of|rather than)\b[^.]{0,40}\b(?:in|to) (?:a )?court\b",
    r"\bhold\w*\b[^.]{0,60}\bharmless\b", r"\bindemnif\w*", r"\b(?:will not|agree not to|covenant not to) sue\b",
    r"\b(?:release|discharge)s?\b[^.]{0,80}\bfrom\b[^.]{0,40}\b(?:liabilit\w*|claims?|damages)\b",
    r"\b(?:give up|giving up|waive\w*|release\w*|relinquish\w*)\b[^.]{0,60}\b(?:claims?|rights?|liabilit\w*)\b",
    r"\b(?:typed|printed) name\b[^.]{0,80}\bsignature\b", r"\btyping (?:my|your) name\b",
    r"\b(?:taken|deducted|withheld|come|comes) (?:out of|from) (?:my|your|the) "
    r"(?:(?:final|last|first|next) )?(?:pay\w*|wages?|salary|checks?|earnings)\b",
    r"\btexts?\b[^.]{0,40}\b(?:messag\w*|me|my|your|you)\b", r"\btext (?:messag\w*|alerts?)\b",
    r"\bsms\b|\bauto[- ]?dial\w*|\bmessage and data rates\b|\bprerecorded\b",
    r"\b(?:us\w+|receiv\w+|send\w*|contact\w*)\b[^.]{0,60}\b(?:marketing|promotion\w*|advertis\w*)\b",
    r"\b(?:marketing|promotional) (?:purposes|e-?mails?|messages|calls|communications|materials|offers)\b",
    r"\boffers\b[^.]{0,40}\bpartners\b",
    r"\b(?:sell|sells|selling|sold|rent|rents|trade)\b[^.]{0,60}\b(?:information|data|details|it)\b",
    r"\b(?:share|shares|sharing|disclose[sd]?|provide[sd]?|give[sn]?)\b[^.]{0,60}\b(?:information|data|details)\b"
    r"[^.]{0,60}\b(?:third[- ]part\w+|partners|affiliates|advertisers|marketers|other (?:compan\w+|employers))\b",
    r"\binventions?\b|\bintellectual property\b|\bassigns?\b[^.]{0,60}\bright, title\b|\bwork (?:made )?for hire\b",
)), re.I)
# A page line asking a phone number for texts: another box's, unless this box's own words take it in
_FOR_TEXTS = re.compile(r"(?=.*\b(?:phone|mobile|cell)\b)(?=.*\b(?:text\w*|sms)\b)", re.I)
_TAKES_IN = re.compile(r"\b(?:above|below|foregoing|preceding|following|text\w*|phone|sms)\b", re.I)


def _evened(words: str) -> str:
    return " ".join(re.sub("[\u2018\u2019\u02bc\u2032]", "'", str(words)).split())


def fingerprint(label: str, terms: str) -> str:
    return hashlib.sha256(_evened(f"{label}\n{terms}").encode("utf-8", "surrogatepass")).hexdigest()


_A_PHONE = re.compile(r"\b(?:phone|mobile|cell)\b", re.I)


def _beside_no_phone(text: str, phones: Collection[str]) -> str:
    """The text less a line asking a phone number for texts that stands right beside a phone box: that box's."""
    lines = text.splitlines()
    keep = [line for i, line in enumerate(lines)
            if not (_FOR_TEXTS.match(line) and not rc._BY_THE_BOX.search(line) and not rc._IN_THEIR_NAME.search(line)
                    and any(p in near for near in lines[max(i - 1, 0):i + 2] for p in phones))]
    return "\n".join(keep)


def terms_of(words: str, box: dict[str, Any], others: Collection[dict[str, Any]], apart: Collection[str],
             windows: Collection[str], form: str = "") -> str:
    """All the words that belong to a box: every word of its form (`form`: formjs.BOX_TERMS_JS), the page's from the
    box before it down to it and on to the next box or the page's buttons, the parts that can't be placed (frames,
    folded sections), and the windows its own links open."""
    label = clean_label(box.get("label") or "")
    rest = [f for f in others if f.get("id") != box.get("id")]
    at = rc._box_at(words, box)
    start = rc._boxes_before(words, at, rest, {str(f.get("kind")) for f in rest})
    end = words.find("\n", at) + 1 or len(words)
    below = words[end:]
    for f in rest:
        if len(name := rc._name_there(words, f)) > 8 and (i := below.find(name)) >= 0:
            below = below[:i]
    below = rc._THE_BUTTONS.split(below, maxsplit=1)[0]
    page = f"{words[start:end]}\n{below}"
    if not _TAKES_IN.search(label):
        phones = [name for f in rest if f.get("kind") not in ("checkbox", "radio_group")
                  and _A_PHONE.search(name := clean_label(f.get("label") or "")[:rc.CUT_MATCHES])]
        page, form = _beside_no_phone(page, phones), _beside_no_phone(form, phones)
    # (the page's lines the form's words don't have already)
    had = _evened(form)
    page = "\n".join(line for line in page.splitlines() if _evened(line) and _evened(line) not in had)
    mine = label[:rc.CUT_MATCHES]
    beside = [p for p in apart if not isinstance(p, rc.Unopened) and (not mine or mine not in p)
              and _evened(p) not in had]
    return "\n".join(x for x in [form.strip(), page.strip(), *beside, *windows] if x.strip())


def read_whole(label: str, terms: str) -> bool:
    """Is there more to these terms than the box's own words?"""
    own = clean_label(label)
    return len(terms.replace(own, " ").split()) >= TERMS_WORDS


def held_by(label: str, terms: str, fields: Collection[dict[str, Any]] = ()) -> str:
    """The line that keeps these terms the person's every time, or "": arbitration, a jury or class waiver, a release
    from liability or of claims, a non-compete, pay cut or taken back (and never.py's other terms of the job), a name
    typed or drawn to sign, a sign-up to texts, calls or marketing. A release of information is none."""
    for f in fields:
        name = clean_label(f.get("label") or "")
        if f.get("kind") not in ("checkbox", "radio_group") and (rc._SIGNATURE.search(name) or rc._SIGNS.search(name)):
            return name[:LINE]
    for s in rc._sentences(f"{clean_label(label)}\n{terms}"):
        plain = rc._HARMLESS.sub(" ", rc._NO_WAIVER.sub(" ", rc._OF_THE_PLACE.sub(" ", rc._NOT_AGREEING.sub(" ", s))))
        kinds = rc._RIGHTS | rc._SIGN_UPS
        if rc._SENT_TO_THEM.search(plain) or rc._IN_THEIR_NAME.search(plain):
            kinds = kinds | {"marketing", rc.EMAILS}
        if (rc._never_for_them(plain, only=kinds) or OTHER_JOB_TERMS.search(plain) or _SIGN_BY_NAME.search(plain)
                or _ALSO_HELD.search(plain)):
            return s[:LINE]
    return ""


def _valid(e: Any) -> bool:
    if not (isinstance(e, dict) and all(isinstance(e.get(k), str) and e[k] for k in _KEYS)):
        return False
    try:
        datetime.date.fromisoformat(e["on"])
    except ValueError:
        return False
    return True


def _read() -> list[dict[str, str]]:
    try:
        got = json.loads((config.home() / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [{k: e[k] for k in _KEYS} for e in got if _valid(e)] if isinstance(got, list) else []


def _write(entries: list[dict[str, str]]) -> None:
    config.ensure_home()
    config.write_text_atomic(config.home() / FILE, json.dumps(entries[-MOST:], indent=1))


def entry_id(e: dict[str, str]) -> str:
    return hashlib.sha256(f"{e['place']}\n{e['sha']}".encode()).hexdigest()[:16]


def add(place: str, employer: str, label: str, sha: str) -> None:
    entry = {"place": place, "sha": sha, "employer": " ".join(employer.split())[:ABOUT] or "this employer",
             "on": datetime.date.today().isoformat(), "about": clean_label(label)[:ABOUT] or "Terms"}
    if not _valid(entry):
        return
    with _LOCK:
        _write([e for e in _read() if entry_id(e) != entry_id(entry)] + [entry])


def find(place: str, sha: str) -> dict[str, str] | None:
    return next((e for e in _read() if e["place"] == place and e["sha"] == sha), None)


def changed_since(place: str, label: str) -> str:
    """The day the person last agreed to terms of this box at this place, or "": for a card whose terms aren't those."""
    about = clean_label(label)[:ABOUT] or "Terms"
    return max((e["on"] for e in _read() if e["place"] == place and e["about"] == about), default="")


def listed() -> list[dict[str, str]]:
    return [{"id": entry_id(e), **{k: e[k] for k in ("employer", "on", "about")}} for e in reversed(_read())]


def forget(which: str) -> bool:
    with _LOCK:
        entries = _read()
        left = [e for e in entries if entry_id(e) != which]
        if len(left) == len(entries):
            return False
        _write(left)
        return True

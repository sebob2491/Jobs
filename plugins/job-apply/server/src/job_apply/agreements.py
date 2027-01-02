""""Agree to these same terms next time": the terms a person read on a job's card and asked the desk to agree to
again at the same employer's site, where every word of them is the same (docs/RULES.md, Notices and attestations).

agreements.json, in the person's job-apply folder, theirs alone. Each entry holds only:
  {"place": the employer's place (learned.place_key), "sha": sha256 of the box's label and its window's words and links,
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
    r"\b(?:not|never|instead of|rather than)\b[^.]{0,40}\b(?:in|to) (?:a )?court(?:room)?\b",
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
    # Arbitration and class waivers by other names
    r"\bimpartial (?:third party|decision[- ]maker)\b|\balternative dispute resolution\b|\bADR\b|\bJAMS\b|\bAAA\b",
    r"\bAmerican Arbitration\b|\bdispute resolution (?:program|plan|process|procedure|policy)\b",
    r"\bindividual (?:basis|capacity) only\b|\bonly (?:on an individual basis|in (?:my|their|your) individual)\b",
    r"\bclaims?\b[^.]{0,80}\b(?:individual (?:basis|capacity)|joined|combined|consolidated)\b",
    r"\b(?:class|collective|representative)\b[^.]{0,60}\b(?:not (?:permitted|allowed)|prohibited)\b",
    r"\bnot (?:join|take part in|participate in)\b[^.]{0,60}\b(?:class|collective)\b",
    # Releases in other words
    r"\b(?:release|discharge)s?\b[^.]{0,120}\b(?:liability|claims|damages)\b|\babsolv\w*",
    r"\bforever discharge|\bfree from (?:any |all )*liabilit\w*|\b(?:no|any) liability to me\b",
    r"\bnot (?:be )?liable\b|\bno\b[^.]{0,60}\b(?:shall|will) be liable\b|\bautomatic (?:telephone )?dial",
    r"\bnot hold\b[^.]{0,80}\bresponsible\b|\bmake no claim\b",
    # A name that signs
    r"\b(?:entering|enter|printing|print|typing) (?:in )?(?:your|my) (?:full |legal |first and last )?name\b",
    r"\bsign and date\b|\bapplicant(?:'s)? signature\b|\bi sign\b|\bname\b[^.]{0,60}\bsignature\b",
    r"\bsignature\b[^.]{0,60}\bname\b",
    # Passed to other employers, or contacted about other jobs
    r"(?=.*\b(?:application|r[e\u00e9]sum[e\u00e9]|profile|details|information)\b)(?=.*\b(?:shar\w+|pass\w*|send\w*|"
    r"forward\w*|disclos\w+|provid\w+|made available|transfer\w*)\b).*\b(?:other (?:compan\w+|employers|businesses)|"
    r"franchise\w+|business partners|companies in (?:our|the) group)\b",
    r"\b(?:contact\w*|call\w*|reach\w*|e-?mail\w*)\b[^.]{0,80}\b(?:other|future|similar|new) "
    r"(?:jobs?|openings?|positions?|opportunit\w+|roles?|vacanc\w+)\b",
    r"\breceive\b[^.]{0,30}\bcalls\b|\bautomated calls\b",
    # A background check's own authorization or disclosure
    r"\b(?:investigative )?consumer (?:investigative )?report\w*|\bFair Credit Reporting\b|\bFCRA\b",
    r"\bbackground (?:check|investigation|screening) (?:authori[sz]ation|disclosure|consent|release)\b",
    r"\bI (?:hereby )?authori[sz]e\b[^.]{0,100}\bbackground (?:check|investigation|screen)",
)), re.I)
# What the owner let the desk agree to again, once the person read it and pressed (Jan 2 2027); the card names each
_COVERS = (
    ("a drug screen", r"\bdrug (?:screen|test)\w*"),
    ("a background check", r"\bbackground (?:check|investigation|screen)\w*"),
    ("a medical exam", r"\bmedical exam\w*|\bphysical exam\w*"),
    ("proof of identity", r"\b(?:proof of (?:your |my )?identity|(?:prove|proves|verify) (?:my|your) identity)\b"),
    ("references", r"\breferences\b|\b(?:former|past|previous|prior) employers\b"),
    ("an electronic signature", r"\belectronic(?:ally)?[- ]?sign\w*|\be-?signature\b"),
)


def _evened(words: str) -> str:
    return " ".join(re.sub("[\u2018\u2019\u02bc\u2032]", "'", str(words)).split())


def fingerprint(label: str, terms: str) -> str:
    return hashlib.sha256(_evened(f"{label}\n{terms}").encode("utf-8", "surrogatepass")).hexdigest()


def covers(terms: str) -> str:
    """The card's line naming which of those the words hold, or ""."""
    has = [name for name, pattern in _COVERS if re.search(pattern, terms, re.I)]
    if not has:
        return ""
    listed = has[0] if len(has) == 1 else " and ".join(has) if len(has) == 2 else \
        f"{', '.join(has[:-1])}, and {has[-1]}"
    return f"These terms also cover {listed}."


# A sentence that only denies selling, sharing or marketing
_DENIED = re.compile(r"\b(?:(?:do|does|will|shall|have|has) (?:not|never)|don't|won't|never)\s+(?:\w+ly\s+)?"
                     r"(?:(?:sell|sold|share|shared|rent|trade)\b(?: or (?:sell|share|rent|trade)\b)?|"
                     r"use\b(?=[^.]*\b(?:marketing|advertis|promot)))", re.I)
_NOT_ONLY = re.compile(r"\b(?:but|except|unless|other than|without|may|might|can|will|shall|must|agree\w*|consent\w*|"
                       r"authori\w*|give|waiv\w*|releas\w*|i|text|call|send|e-?mail|contact|receive)\b", re.I)
# Speaks of agreeing or a document: words outside the box and its window that stop the offer
_SPEAKS = re.compile(
    r"terms|condition|polic|notice|agreement|arbitrat|release|waiver|consent|privacy|disclosure|statement|handbook|"
    r"\brules\b|code of|\b(?:agree\w*|accept\w*|acknowledg\w*|certif(?:y|ies)|attest\w*|authori[sz](?:e|es|ing)|"
    r"waiv\w*|binding|bound|claims?|documents?)\b", re.I)
_TEXTS = re.compile(r"\b(?:sms|text(?:s|ing)?|text messag\w*)\b", re.I)
_A_PHONE = re.compile(r"\b(?:phone|mobile|cell)\b", re.I)
_MORE_THAN_TEXTS = re.compile(r"\b(?:terms|above|below|foregoing|agreement|arbitrat\w*|waiv\w*|releas\w*|claims?)\b",
                              re.I)
_OF_THIS_BOX = re.compile(r"\bI\b|\b(?:box|click\w*|check(?:ing)?|tick\w*)\b", re.I)
_A_NAME = re.compile(r"\W*(?:(?:your|my) )?(?:full |legal |full legal |printed |typed )name\W*", re.I)
_A_DATE = re.compile(r"\W*(?:today'?s )?date\W*", re.I)


def _only_denies(s: str) -> bool:
    left, n = _DENIED.subn(" DENIED ", _evened(s))
    return bool(n) and not _NOT_ONLY.search(left)


def for_texts(line: str) -> bool:
    """A line about texts and nothing more: a phone box's or option's where it stands beside one (speaks)."""
    return bool(_TEXTS.search(line) and not _MORE_THAN_TEXTS.search(line) and not _OF_THIS_BOX.search(line))


def speaks(rest: str) -> bool:
    """Do the page's other words speak of agreeing or of a document? A line about texts beside a phone box or option
    is that one's."""
    lines = rest.splitlines()
    for i, line in enumerate(lines):
        if (for_texts(line) and any(_A_PHONE.search(near) for near in [*lines[max(i - 1, 0):i], *lines[i + 1:i + 2]])):
            continue
        if _SPEAKS.search(line) or held_by("", line):
            return True
    return False


def _signed_after(fields: list[dict[str, Any]], box_id: str) -> str:
    """A bare name or date box right after the box signs it as a signature box does."""
    at = next((i for i, f in enumerate(fields) if f.get("id") == box_id), len(fields))
    for f in fields[at + 1:at + 3]:
        name = clean_label(f.get("label") or "")
        if f.get("kind") not in ("checkbox", "radio_group") and (_A_NAME.fullmatch(name) or _A_DATE.fullmatch(name)):
            return name
    return ""


def held_by(label: str, terms: str, fields: Collection[dict[str, Any]] = (), box_id: str = "") -> str:
    """The line that keeps these terms the person's every time, or "": arbitration, a jury or class waiver, a release
    from liability or of claims, a non-compete, pay cut or taken back (and never.py's other terms of the job), a name
    typed or drawn to sign, a sign-up to texts, calls or marketing. A release of information is none."""
    if pair := _signed_after(list(fields), box_id):
        return pair[:LINE]
    for f in fields:
        name = clean_label(f.get("label") or "")
        if f.get("kind") not in ("checkbox", "radio_group") and (rc._SIGNATURE.search(name) or rc._SIGNS.search(name)):
            return name[:LINE]
    for s in rc._sentences(f"{clean_label(label)}\n{terms}"):
        if _only_denies(s):
            continue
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

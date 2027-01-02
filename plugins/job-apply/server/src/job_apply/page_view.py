""""The page it stopped on", a stopped job's card: its headings, its errors and every box of the form in order, as
the desk read them when it stopped. Read-only.

Words only. Nothing here holds what a box holds: a box is "filled", "empty" or "the site says: ...", and whatever a
box held is taken out of every other word kept (a heading or an error can repeat it)."""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any

from . import autofill, config, never, pipeline
from .review_check import _SIGNATURE, _TO_SIGN, agrees_to, signs_away

_KINDS = {"radio_group": "pick one", "select": "list", "listbox": "list", "combobox": "list",
          "checkbox_group": "pick any", "checkbox": "tick box", "file": "file", "password": "password",
          "date": "date"}
_PICKS = ("radio_group", "select", "listbox", "combobox", "checkbox_group")
_AGREEMENT = re.compile(r"\bagree|\bconsent|\backnowledg|\battest|\bcertify|\bcertifies|\bcertifying|\barbitrat|"
                        r"\bwaiv|\bi release\b|\brelease (?:of|and)\b|\bterms (?:of|and)\b|\bprivacy\b|"
                        r"\bi have (?:read|received|reviewed)\b", re.I)
# A bot check's or a security question's box
_BOT = re.compile(r"captcha|not a robot|i am human|security (?:question|answer)|maiden name|"
                  r"(?:letters|characters|numbers|text|word) (?:shown|you see|above|below|"
                  r"(?:in|on|from) (?:the |this )?(?:image|picture|box))|"
                  r"\b\d+\s*(?:\+|plus|times|minus)\s*\d+|(?:first|childhood) (?:pet|school|car|street|friend)|"
                  r"name of your (?:first )?pet|city (?:were you|you were) born|"
                  r"favou?rite (?:teacher|book|movie|food)", re.I)
# A box typed into that takes a code, a PIN, a bank's or a card's number. "Code" and "verify" are ordinary words: only
# as the whole label, or a code to enter or one sent
_SECRET = re.compile(r"\bpin\b|\botp\b|\bpass ?(?:word|code|phrase)\b|\brouting (?:number|no\b|#)|\biban\b|"
                     r"\bswift code\b|\bbank (?:account|number|details)|account (?:number|no\b|#)|"
                     r"(?:credit|debit) card|card (?:number|no\b|#)|\bcv[vc]\b|"
                     r"\b(?:enter|sent|received?)\b[^.?]{0,40}\bcodes?\b|"
                     r"\bcodes?\b[^.?]{0,40}\b(?:sent|received)\b", re.I)
_CODE_LABEL = re.compile(r"\W*(?:(?:your|the|\d[- ]?digit|access|auth\w*|confirmation|security|sms|text|verification|"
                         r"e-?mail|one[- ]time|invite) ){0,3}(?:code|verification|verify)(?: number)?\W*", re.I)
_TYPING = re.compile(r"\btyping (?:in )?(?:your|my) (?:full |legal |full legal )?name\b", re.I)
WORDS_READ = 40_000  # the page's words read for the view: a longer page isn't known whole
_THEIRS_TO_ANSWER = re.compile(r"\bgender\b|\brace\b|\bethnic|\bhispanic|\blatin|\bveteran|\bdisabilit|"
                               r"sexual orientation|\bconvict|\bfelony\b|\bcriminal|\bmisdemean|\boffen[cs]e", re.I)
_SIGNS_IN = re.compile(r"e-?mail|user ?(?:name|id)\b|\blog ?in\b", re.I)
_SIGN_IN_NEEDS = ("sign_in", "email_code", "bot_check", "captcha")
YOURS = "yours to do in the application window"
YOURS_TO_ANSWER = "yours to answer"


def _words(f: dict[str, Any]) -> str:
    """Everything said with a box."""
    parts = [f.get(k) for k in ("section", "label", "sublabel", "about", "words_before", "around", "group")]
    return " ".join(str(p) for p in [*parts, *(f.get("options") or [])] if p)


def _signs(f: dict[str, Any]) -> bool:
    """A signature, initials, or a name typed to certify or agree."""
    words = _words(f)
    return bool(_SIGNATURE.search(words) or _TYPING.search(words) or _TO_SIGN.fullmatch(str(f.get("label") or "")))


def _said_of(f: dict[str, Any]) -> str:
    """A box's own name and hints."""
    return " ".join(str(f.get(k) or "") for k in ("label", "sublabel", "about", "words_before"))


def _secret(f: dict[str, Any]) -> bool:
    """A password's, a code's, a PIN's, an identity, bank or card number's box."""
    if f.get("kind") == "password" or pipeline._code_box(f) or autofill.typed_id(f):
        return True
    typed = (f.get("kind") or "text") not in (*_PICKS, "checkbox", "file")
    return bool(typed and (_SECRET.search(_said_of(f)) or _CODE_LABEL.fullmatch(str(f.get("label") or ""))))


def _yours(f: dict[str, Any], held: Collection[str]) -> bool:
    """Is this box the person's to do: a code's, an ID number's or a bot check's, a signature, an agreement, consent
    or waiver?"""
    if _secret(f) or str(f.get("id")) in held or f.get("aside") or _signs(f) or _BOT.search(_said_of(f)):
        return True
    if _AGREEMENT.search(_words(f)) or never.without_at_will(_words(f)) != _words(f):  # (employment at will)
        return True
    answers = f.get("options") or ["Yes"]
    # (agrees_to calls any question that names marketing or a promotion one: in a list or a yes / no, it's ordinary)
    spare = (None, "marketing") if f.get("kind") in _PICKS else (None,)
    return any(agrees_to(f, a) not in spare for a in answers if autofill.polarity(str(a)) is not False)


def _empty(f: dict[str, Any]) -> bool:
    return bool(f.get("missing")) or autofill.is_empty_value(f.get("value")) or pipeline.unset_choice(f)


def _values(data: dict[str, Any], prof: config.Profile | None, typed: Collection[str]) -> tuple[list[str], list[str]]:
    """What no word kept may say: the person's contact details and address, and what the page's boxes hold."""
    own = [str(prof.get(f"personal.{k}") or "") for k in (
        "first_name", "last_name", "email", "phone", "address.line1", "address.line2", "address.city", "address.state",
        "address.zip")] if prof else []
    own += [prof.full_name] if prof else []
    held = [str(v) for f in data.get("fields") or [] if f.get("kind") != "password"
            for v in (f["value"] if isinstance(f.get("value"), list) else [f.get("value")])
            if isinstance(v, str)]
    return ([*own, *typed], held)


def _without(text: str, values: Collection[str], least: int, options: Collection[str] = (),
             names: bool = False) -> str:
    """`text` less the values. A list's own option is an ordinary word (but one with a number in it: an address);
    with `names`, a single word is a name, taken out only as it's written. A number is known by its digits."""
    for value in sorted({v.strip() for v in values}, key=len, reverse=True):
        digits = sum(c.isdigit() for c in value)
        if len(value) < least or value.lower() in ("yes", "true", "false", "none", "(set)", "on", "off"):
            continue
        if not digits and value.casefold() in options:
            continue
        cased = names and " " not in value and "@" not in value
        text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", "\u2026", text, flags=0 if cased else re.I)
        if digits >= 4:
            spaced = r"[\s\-.()/]*".join(re.escape(c) for c in value if c.isalnum())
            text = re.sub(rf"(?<!\w){spaced}(?!\w)", "\u2026", text, flags=re.I)
    return text


# An identity number or a code a heading or an error shows that the desk never knew
_SHOWN = [(re.compile(pattern, re.I), put) for pattern, put in (
    (r"(?<!\d)\d{3}[-. ]\d{2}[-. ]\d{4}(?!\d)", "\u2026"),
    (r"(\b(?:ssn|social security)\b[^\d\n]{0,20})\d(?:[ -]?\d){8}", "\\1\u2026"),
    (r"((?<!zip )(?<!job )(?<!dress )\bcode\b[^.\n\d]{0,12}?)\b(?=[A-Z-]*\d)[A-Z\d-]{4,}\b", "\\1\u2026"),
    # (after "code:", "OTP is" and the like: letters in capitals, or a word with a number in it)
    (r"((?<!zip )(?<!job )(?<!dress )\b(?:code|otp|pin|key)(?: is\b|:)[ :]*)"
     r"(?:(?-i:[A-Z][A-Z\d-]{3,})|[a-z-]*\d[a-z\d-]{3,})(?![\w-])", "\\1\u2026"))]
# In a sentence that says one of these, any run of four digits or more goes
_NUMBERED = re.compile(r"\b(?:codes?|otp|pins?|access key|verif(?:y|ied|ication)|pass ?(?:code|word)s?|ssn|passport|"
                       r"licen[cs]e|member ?id|tax ?(?:payer )?id|bank account|account (?:number|no\b|#)|"
                       r"routing number)\b", re.I)
_NOT_ONE = re.compile(r"\b(?:zip|job|dress) code\b", re.I)
_DIGITS = re.compile(r"\d(?:[ -]?\d){3,}")
# A heading that names one of these and ends before saying it: the next heading is it
_TO_COME = re.compile(r"(?::|\bis)\W*$", re.I)


def _unnumbered(text: str) -> str:
    return "".join(_DIGITS.sub("\u2026", s) if _NUMBERED.search(_NOT_ONE.sub("", s)) else s
                   for s in re.split(r"(?<=[.!?])(\s+)", text))


def _after_its_name(raw: list[str], cleaned: list[str]) -> list[str]:
    """`cleaned`, with what follows "Your password is:" (a code, an access key) taken out whole."""
    named = [bool(_TO_COME.search(t) and (_PASSWORDS.search(t) or _NUMBERED.search(_NOT_ONE.sub("", t))))
             for t in raw]
    return ["\u2026" if n and named[n - 1] else t for n, t in enumerate(cleaned)]


# (a few words of which a page in English holds at least one)
_ENGLISH = re.compile(r"\b(?:the|and|your|you|please|this|with|apply|application|"
                      r"required|sign in|enter|submit|upload|select|first name|last name)\b", re.I)
NOT_ENGLISH = "This page isn't in English, so its headings and errors aren't shown: only its boxes' questions."


def _says(f: dict[str, Any], errors: list[str], asked: dict[str, Any]) -> str:
    """What the site says is wrong with a box, or ""."""
    if f.get("refused"):
        return str(f["refused"])
    mine = str(f.get("site_says") or "")
    if not (f.get("invalid") or f.get("bad") or asked.get("error")):
        return ""
    label = pipeline.clean_label(str(f.get("label") or "")).lower()
    for error in errors:
        if mine and (error in mine or mine in error) or len(label) > 2 and label in error.lower():
            return error
    return mine or str(asked.get("error") or "what's in it isn't taken")


# In a heading's or an error's sentence about a password, only these words stay: any other may be the password
_PASSWORDS = re.compile(r"\bpass ?(?:word|code|phrase)s?\b", re.I)
_OF_PASSWORDS = frozenset(
    "a an and any are at be been by can cannot can't characters character case click contain contains confirm correct "
    "create current digit digits do does don't doesn't each email enter entered error field for forgot forget from has "
    "have here if in incorrect info information invalid is isn't it least letter letters long longer lower lowercase "
    "match matches maximum minimum more must need needs new no not number numbers of old one or password passwords "
    "passcode passcodes passphrase pass word code please re-enter required requirements requirement reset same set "
    "short should sign special spaces strong symbol symbols temporary than that the them there this to too try again "
    "two up upper uppercase use username user valid weak with without wrong you your account address".split())


def _no_password(text: str) -> str:
    def known(m: re.Match[str]) -> str:
        word = m.group(0).strip(".,:;!?()*\"\u201c\u201d").casefold().replace("\u2019", "'")
        return m.group(0) if not word or word in _OF_PASSWORDS or word.isdigit() and len(word) < 3 else "\u2026"
    return "".join(re.sub(r"\S+", known, s) if _PASSWORDS.search(s) else s for s in re.split(r"(?<=[.!?])(\s+)", text))


def view(data: dict[str, Any], run: Any, words: str = "", hidden: Collection[str] = (),
         langs: Collection[str] = ()) -> dict[str, Any]:
    """The page as the card shows it, from a read of it (Browser.peek, `words` its text; `langs`, its frames'
    `lang`). `hidden`: what's this run's alone (Applier._report_hidden)."""
    english = (all(x.strip().lower().startswith("en") for x in langs) and bool(_ENGLISH.search(words)))
    try:
        prof: config.Profile | None = config.Profile.load()
    except Exception:
        prof = None
    fields = [f for f in data.get("fields") or [] if isinstance(f, dict) and not pipeline._page_chrome(f)]
    own, held_values = _values(data, prof, run.ids_typed)
    errors = [" ".join(str(e).split()) for e in data.get("errors") or []]
    by_id = {str(q.get("id")): q for q in run.questions}
    sign_in = run.need in _SIGN_IN_NEEDS or run.captcha
    account = any(f.get("kind") == "password" for f in fields)  # (beside one, the name it signs in with is its own)
    buttons = [str(a.get("text") or "") for a in data.get("actions") or [] if isinstance(a, dict)]
    held = {*signs_away(words, fields, headings=data.get("headings") or (), buttons=buttons),
            *(str(f.get("id")) for f in pipeline._security_boxes(fields, data.get("headings")))}
    options_said = {str(o).strip().casefold() for f in fields for o in f.get("options") or []}
    secret_boxes = [f for f in fields if _secret(f)]
    secrets = [str(f["value"]) for f in secret_boxes if isinstance(f.get("value"), str)]

    def clear(text: str, least: int = 3) -> str:
        """Every private thing out of a heading, an error, a question, a hint or a choice (`least`: the shortest of
        the page's boxes' values taken out)."""
        text = _without(_without(text, own, 2, names=True), held_values, least, options_said)
        text = _without(_without(text, hidden, 3, options_said), secrets, 3)
        for pattern, put in _SHOWN:
            text = pattern.sub(put, text)
        return _unnumbered(text)

    # (while a password's, a code's or an ID's box is marked wrong, a message tied to no other box may be about it)
    wrong = {str(f.get("id")) for f in fields if _says(f, errors, by_id.get(str(f.get("id"))) or {})}
    if any(str(f.get("id")) in wrong for f in secret_boxes):
        others = [(str(f.get("site_says") or ""), pipeline.clean_label(str(f.get("label") or "")).lower())
                  for f in fields if str(f.get("id")) in wrong and f not in secret_boxes]
        tied = [e for e in errors if any(mine and (e in mine or mine in e) or len(name) > 2 and name in e.lower()
                                         for mine, name in others)]
        errors = [*tied, "the site refused it"] if len(tied) < len(errors) else tied
    boxes = []
    for n, f in enumerate(fields):
        fid, kind = str(f.get("id")), str(f.get("kind") or "text")
        asked = by_id.get(fid) or {}
        said = _says(f, errors, asked)
        if said and f in secret_boxes:
            said = "the site refused it"
        state = f"the site says: {said}" if said else "empty" if _empty(f) else "filled"
        section, label = str(f.get("section") or ""), str(f.get("label") or "")
        question = clear(f"{section}: {label}" if section and section != label else label, 6)
        for extra in (f.get("sublabel"), f.get("row_text")):
            question += f" ({clear(str(extra))})" if extra else ""
        options = [str(o) for o in f.get("options") or asked.get("options") or []]
        yours = _yours(f, held) or bool(sign_in) or account and bool(_SIGNS_IN.search(label))
        if said:
            state = _no_password(clear(state)) if english else "the site says it's wrong"
        boxes.append({
            "id": fid, "question": question or "(a box with no words of its own)",
            "kind": "date" if f.get("date") or f.get("input_type") in ("date", "month") else _KINDS.get(kind, "text"),
            "choices": [clear(o) for o in options] if options or kind in _PICKS else None,
            "required": bool(f.get("required") or f.get("missing")), "state": state,
            "mine": "" if state == "filled" else YOURS if yours or f.get("editable")
            else YOURS_TO_ANSWER if _THEIRS_TO_ANSWER.search(_words(f)) else "",
            "asked": bool(asked)})
    headings = [" ".join(str(h).split()) for h in data.get("headings") or []]
    shown_headings = _after_its_name(headings, [_no_password(clear(h)) for h in headings])
    clean = _after_its_name(errors, [_no_password(clear(e)) for e in errors])
    return {"headings": shown_headings if english else [], "errors": list(dict.fromkeys(clean)) if english else [],
            "boxes": boxes, "loading": bool(data.get("loading")), **({} if english else {"note": NOT_ENGLISH})}


def shown(page: dict[str, Any], run: Any) -> dict[str, Any]:
    """The view as the page's fold gets it, by the card as it is now."""
    on_card = {str(q.get("id")) for q in run.questions}
    return {**page, "boxes": [{**b, "asked": b["id"] in on_card} for b in page["boxes"]]}

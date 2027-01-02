""""Agree to these same terms next time": the terms a person read on a job's card and asked the desk to agree to
again at the same employer's site, where every word of them is the same (docs/RULES.md, Notices and attestations).
Offered only for terms on the shipped list of texts that were read (KNOWN).

agreements.json, in the person's job-apply folder, theirs alone. Each entry holds only:
  {"place": the employer's place (learned.place_key), "sha": fingerprint() of the label, the terms and their links,
   "employer": the employer's name as the tracker has it, "on": the day they agreed, "YYYY-MM-DD",
   "about": the box's label, cut short, to name it}
Never the terms' words. Only the person's own press on the card adds one (desk.Desk._take_answers)."""

from __future__ import annotations

import datetime
import hashlib
import html
import json
import re
import threading
from collections.abc import Collection
from typing import Any

import yaml

from . import config
from .autofill import clean_label

FILE = "agreements.json"
MOST = 500
ABOUT = 80  # characters of a box's label kept to name its terms
KNOWN = config.PLUGIN_ROOT / "data" / "known_terms.yaml"
_KEYS = ("place", "sha", "employer", "on", "about")
_LOCK = threading.Lock()
_TEXTS = re.compile(r"\b(?:sms|text(?:s|ing)?|text messag\w*)\b", re.I)
_MORE_THAN_TEXTS = re.compile(r"\b(?:terms|above|below|foregoing|agreement|arbitrat\w*|waiv\w*|releas\w*|claims?)\b",
                              re.I)
_OF_THIS_BOX = re.compile(r"\bI\b|\b(?:box|click\w*|check(?:ing)?|tick\w*)\b", re.I)
# A tag of the serialized page (a quoted value may hold a ">")
_TAG = re.compile(r"""<(?:[^>"']|"[^"]*"|'[^']*')*>""")
_PARTS = ("label", "text", "links")


def _sha(words: str) -> str:
    return hashlib.sha256(words.encode("utf-8", "surrogatepass")).hexdigest()


def text_of(markup: str) -> str:
    """The words of the terms' element as they are hashed: every tag one space, entities decoded, every run of
    whitespace one space. Words the page's CSS hides count too, and so does every invisible character."""
    return " ".join(html.unescape(_TAG.sub(" ", markup)).split())


def digests(label: str, markup: str, links: Collection[str]) -> dict[str, str]:
    """The three sha256 sums of what a box's agreement is: its label's words, the terms' words, and its links."""
    return {"label": _sha(" ".join(label.split())), "text": _sha(text_of(markup)),
            "links": _sha("\n".join(sorted(set(links))))}


def fingerprint(got: dict[str, str]) -> str:
    """digests() as the one sum kept in agreements.json."""
    return _sha("\n".join(got[k] for k in _PARTS))


def known(got: dict[str, str]) -> list[str] | None:
    """What the card says a text on the shipped list holds (data/known_terms.yaml: each one read, and found to hold
    nothing but what may be agreed to ahead), or None where these three sums are no entry's. No list, no offer."""
    try:
        entries = yaml.safe_load(KNOWN.read_text(encoding="utf-8")) or []
        for e in entries:
            if all(e.get(k) == got[k] for k in _PARTS) and e.get("read"):
                covers = e.get("covers")  # (an entry that doesn't say what its text holds is no entry)
                if not (isinstance(covers, list) and covers and all(isinstance(line, str) for line in covers)):
                    return None
                "".join(covers).encode()
                return list(covers)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, yaml.YAMLError):
        pass
    return None


def for_texts(line: str) -> bool:
    """A line about texts and nothing more: a phone box's or option's where it stands beside one."""
    return bool(_TEXTS.search(line) and not _MORE_THAN_TEXTS.search(line) and not _OF_THIS_BOX.search(line))


def _valid(e: Any) -> bool:
    if not (isinstance(e, dict) and all(isinstance(e.get(k), str) and e[k] for k in _KEYS)):
        return False
    try:
        "".join(e[k] for k in _KEYS).encode()  # (a lone surrogate: an id of it couldn't be made)
        datetime.date.fromisoformat(e["on"])
    except ValueError:
        return False
    return True


def _read(strict: bool = False) -> list[dict[str, str]]:
    """The entries kept. A file that can't be opened just now (another program has it: Windows) counts as none, except
    with `strict`, which raises OSError: a write over it would lose every other entry."""
    try:
        got = json.loads((config.home() / FILE).read_text(encoding="utf-8"))
    except OSError as e:
        if strict and not isinstance(e, FileNotFoundError):
            raise
        return []
    except (ValueError, RecursionError):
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
        _write([e for e in _read(strict=True) if entry_id(e) != entry_id(entry)] + [entry])


def find(place: str, sha: str, strict: bool = False) -> dict[str, str] | None:
    return next((e for e in _read(strict) if e["place"] == place and e["sha"] == sha), None)


def changed_since(place: str, label: str) -> str:
    """The day the person last agreed to terms of this box at this place, or "": for a card whose terms aren't those."""
    about = clean_label(label)[:ABOUT] or "Terms"
    return max((e["on"] for e in _read() if e["place"] == place and e["about"] == about), default="")


def listed() -> list[dict[str, str]]:
    return [{"id": entry_id(e), **{k: e[k] for k in ("employer", "on", "about")}} for e in reversed(_read())]


def forget(which: str) -> bool:
    with _LOCK:
        entries = _read(strict=True)
        left = [e for e in entries if entry_id(e) != which]
        if len(left) == len(entries):
            return False
        _write(left)
        return True

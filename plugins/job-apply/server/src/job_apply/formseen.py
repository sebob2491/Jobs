"""What the desk keeps of the forms it got through, so a stop can say the site changed since.

formseen.json, in the person's job-apply folder, theirs alone. For each employer's place (learned.place_key) where the
desk got through an application to its review page, or to a Submit: the day it last did, and short hashes of the pages
it got through (learned.page_key of their headings and boxes' labels), of each box's label and of each heading. Never
the words themselves, an address, a value, anything typed, an email or a name. A heading or box label is left out
(never hashed) when it holds an "@", a run of four digits, or any word of three letters or more from the person's
own name (first, last, full) or the start of their email. What is hashed is everything else on the page: headings
and labels as an employer's site words them. Read only by the desk on this computer;
never sent anywhere, never in a problem report (a note says only yes or no and the day).

Each entry: {"place": str, "on": "YYYY-MM-DD", "pages": {hash: day}, "labels": {hash: day}, "heads": {hash: day}}.
Every function reads the file again and writes it whole, under one lock, and never raises: a file that doesn't read is
"nothing kept". The pipeline decides when to keep and when to ask; nothing here changes what the desk fills, presses
or decides. `check` says something only for a page that is plainly new at a place: its key, every heading and every
label unseen there (a posting's own questions or a box shown after another answer is not that).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import threading
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from . import config, learned

FILE = "formseen.json"
KEEP_DAYS = 180
MOST_PLACES = 300
MOST_PAGES, MOST_LABELS, MOST_HEADS = 80, 600, 120  # per place, the oldest day first out
# the desk's own stops (never a question, a bot check, a sign-in, an email, a notice, an assessment, the site's own
# trouble or the person's Submit) that may say the form changed
DESK_FAULTS = frozenset({"no_step_button", "step_not_saved", "button_greyed", "no_way_in", "box_not_filled",
                         "box_refused_answer", "upload_not_kept", "review_errors"})
_LOCK = threading.Lock()
_PERSONAL = re.compile(r"@|\d{4}")  # a label or heading holding an email or a run of digits: left out
_HASH = re.compile(r"[0-9a-f]{16}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_SETS = (("pages", MOST_PAGES), ("labels", MOST_LABELS), ("heads", MOST_HEADS))


def hash16(text: str) -> str:
    return hashlib.sha256(" ".join(str(text).split()).casefold().encode("utf-8")).hexdigest()[:16]


def shape(headings: Iterable[Any], labels: Iterable[Any], own: Iterable[str] = ()) -> dict[str, Any] | None:
    """A page as kept: its key and the hashes of its labels and headings (already cleaned by the caller). Words that are
    empty, hold an email or a run of digits, or hold a word of `own` (the person's own name words, 3 letters or more)
    are left out. None when nothing is left."""
    mine = {w.casefold() for w in own if len(w) >= 3}

    def clean(items: Iterable[Any]) -> list[str]:
        out = [" ".join(str(x).split()) for x in items]
        return [x for x in out if x and not _PERSONAL.search(x)
                and not (mine and mine & set(re.findall(r"[^\W\d_]+", x.casefold())))]

    heads, labs = clean(headings), clean(labels)
    if not heads and not labs:
        return None
    return {"page": learned.page_key(heads, labs), "labels": sorted({hash16(x) for x in labs}),
            "heads": sorted({hash16(x) for x in heads})}


def _days(got: Any) -> dict[str, str]:
    if not isinstance(got, dict):
        return {}
    return {k: v for k, v in got.items() if isinstance(k, str) and _HASH.fullmatch(k)
            and isinstance(v, str) and _DAY.fullmatch(v)}


def _read() -> list[dict[str, Any]]:
    try:
        got = json.loads((config.home() / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(got, list):
        return []
    out: list[dict[str, Any]] = []
    for e in got:
        if (isinstance(e, dict) and isinstance(e.get("place"), str) and e["place"]
                and isinstance(e.get("on"), str) and _DAY.fullmatch(e["on"])
                and all(isinstance(e.get(k), dict) for k, _ in _SETS)):
            out.append({"place": e["place"], "on": e["on"], **{k: _days(e[k]) for k, _ in _SETS}})
    return out


def _write(entries: list[dict[str, Any]]) -> None:
    entries = sorted(entries, key=lambda e: e["on"])[-MOST_PLACES:]
    config.ensure_home()
    config.write_text_atomic(config.home() / FILE, json.dumps(entries, indent=1))


def _cutoff(today: str) -> str:
    return (date.fromisoformat(today) - timedelta(days=KEEP_DAYS)).isoformat()


def keep(place: str, shapes: list[dict[str, Any]], today: str) -> None:
    """Keep that the desk got through these pages at this place on `today`. Never raises."""
    if not place or not shapes or not _DAY.fullmatch(today):
        return
    with contextlib.suppress(Exception), _LOCK:
        entries = _read()
        entry = next((e for e in entries if e["place"] == place), None)
        if entry is None:
            entry = {"place": place, "on": today, "pages": {}, "labels": {}, "heads": {}}
            entries.append(entry)
        entry["on"] = today
        for s in shapes:
            if not isinstance(s, dict) or not _HASH.fullmatch(str(s.get("page"))):
                continue
            entry["pages"][s["page"]] = today
            for key, name in (("labels", "labels"), ("heads", "heads")):
                for h in s.get(key) or []:
                    if isinstance(h, str) and _HASH.fullmatch(h):
                        entry[name][h] = today
        cut = _cutoff(today)
        for name, most in _SETS:
            kept = {h: d for h, d in entry[name].items() if d >= cut}
            entry[name] = dict(sorted(kept.items(), key=lambda kv: kv[1])[-most:])
        entries = [e for e in entries if e["on"] >= cut]
        _write(entries)


def check(place: str, stopped: dict[str, Any] | None, today: str) -> str | None:
    """The day the desk last got through here, when the page it stopped on is plainly new at this place: its key, every
    heading and every label unseen there (a page with no boxes: none of its headings seen, and it has one). None
    otherwise: no place, no page, no record younger than KEEP_DAYS, or a page that may only be another posting's
    questions or a box shown after another answer. Never raises."""
    if not place or not stopped or not _DAY.fullmatch(today):
        return None
    try:
        with _LOCK:
            entry = next((e for e in _read() if e["place"] == place), None)
        if entry is None or entry["on"] < _cutoff(today):
            return None
        labels, heads = stopped.get("labels") or [], stopped.get("heads") or []
        if (stopped["page"] in entry["pages"] or any(h in entry["heads"] for h in heads)
                or any(h in entry["labels"] for h in labels) or not (heads or labels)):
            return None
        if not labels and not heads:
            return None
        return entry["on"]
    except Exception:
        return None


def forget_all() -> None:
    with contextlib.suppress(Exception), _LOCK:
        (config.home() / FILE).unlink(missing_ok=True)

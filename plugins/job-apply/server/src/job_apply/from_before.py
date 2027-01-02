"""The questions on a waiting job's card that are answered from before: by an answer remembered on another card, a
common question, a fact about the person's background or the profile as it is now, or by the person for this application
on the Questions sheet. The card folds them into one line, with the answer to see and to change, and asks the rest.

An answer counts here only where the desk's next fill puts it in by itself: what autofill.resolve_field finds for the
box (the very function the fill uses), as the box's own choices have it. Whatever a card asks each time, or for its own
application alone, is asked as ever. Nothing is filled, remembered or given here: this says only what the card shows."""

from __future__ import annotations

import contextlib
import re
from typing import Any

from . import autofill, config
from .review_check import agrees_to

# What a card asks each time, whatever is kept (the marks a question carries: pipeline's _pause, autofill's _id_flags,
# pipeline_filling's _boxes_asked): an answer the page refused, an account form's own, an agreement's (`about`, what the
# page says it agrees to), an ID at an employer, one past job's or school's, one the page doesn't name, one of several
# boxes with the same words, a skill's level, or one left to the person's own hands
ASKED_EACH_TIME = ("error", "account", "about", "employer_id", "own_id", "id_unsure", "each_time", "one_entrys",
                   "unnamed", "twin", "in_browser", "take_out", "skill_row", "unmatched")
# (the words the card itself takes for a consent's: its Remember starts unticked there, desk.html's question)
_CONSENT = re.compile(r"agree|consent|certify|acknowledg|terms|attest", re.I)
# What has been looked up for a run's questions already (found), by each question's own dict: for one look at them all
Looked = dict[int, autofill.Answer | None]
_PICKED = ("select", "listbox", "combobox", "radio_group", "checkbox_group")


def found(run: Any, q: dict[str, Any], prof: config.Profile, job: dict[str, Any] | None,
          looked: Looked | None = None) -> autofill.Answer | None:
    """What the fill would find for a card's question now (autofill.resolve_field), None for nothing."""
    if looked is not None:
        if id(q) not in looked:
            looked[id(q)] = found(run, q, prof, job)
        return looked[id(q)]
    # (with what the page says over and round it, which may be why the fill gives it no remembered answer; and never one
    # remembered from this job's card for another box with the same words)
    field = {k: q[k] for k in ("id", "label", "kind", "options", "section", "sublabel", "role", "group", "around",
                               "above", "heading", "named_by", "skill_row", "school_shown", *autofill.TAKES,
                               *autofill.UNIT_MARKS,
                               *(autofill.PHENOMS if q.get("phenom") else ()))
             if k in q}
    if autofill.not_asked(q, run.remembered):
        field["unasked"] = True
    try:
        return autofill.resolve_field(field, prof, job)
    except Exception:  # (a box the rules can't read: the person's)
        return None


_IDS: tuple[Any, frozenset[str]] = (None, frozenset())


def _ids(prof: config.Profile) -> frozenset[str]:
    """autofill.remembered_ids, kept until the profile or the answers change: asked for each question of each card at
    the page's every poll."""
    global _IDS
    if prof.made_from is None or _IDS[0] != prof.made_from:
        _IDS = (prof.made_from, frozenset(autofill.remembered_ids(prof)))
    return _IDS[1]


def answer(run: Any, q: dict[str, Any], prof: config.Profile, job: dict[str, Any] | None,
           looked: Looked | None = None) -> str | None:
    """The answer the fill puts in this question's box by itself, as the card shows it; None where the card asks it."""
    from .pipeline import once_key, own_key  # (pipeline reads this module)

    label = str(q.get("label") or "")
    if not label or any(q.get(k) for k in ASKED_EACH_TIME) or _CONSENT.search(label) or autofill.typed_id(q):
        return None
    major = ""
    if (key := once_key(run.once, q)) in run.once:  # (theirs, for this application: the sheet's)
        value = run.once[key]
    else:
        ans = found(run, q, prof, job, looked)
        if ans is None:
            return None
        value, major = ans.value, autofill.degree_major(ans.rule, prof)
    if value in (None, "", autofill.SKIP) or isinstance(value, (list, dict)) \
            or agrees_to({**q, "words_before": str(q.get("words_before") or "")}, value) \
            or str(value).strip() in _ids(prof):
        return None
    said: str | None
    if q.get("kind") == "checkbox":
        yes = autofill.polarity(value)
        said = None if yes is None else "Yes" if yes else "No"
    elif q.get("options"):
        said = autofill.choose_option(value, q["options"], major=major)
    else:  # (a list whose choices the card hasn't got: which of them it would be can't be said)
        said = None if q.get("kind") in _PICKED else str(value)
    return None if said is None or run.wont_take.get(own_key(q)) == said else said


def keep_refused(run: Any, job: dict[str, Any] | None) -> None:
    """A job has just stopped with questions, and neither the profile nor the remembered answers changed since its page
    was filled: what would answer one of them was there for the fill, and isn't in its box. Kept (Run.wont_take), so
    that the card asks it, until there is another answer."""
    from .pipeline import own_key

    prof = config.Profile.load()
    for q in run.questions:
        if (said := answer(run, q, prof, {**(job or {}), "company": run.company})) is not None:
            run.wont_take[own_key(q)] = said


def answers(run: Any, prof: config.Profile, job: dict[str, Any] | None,
            looked: Looked | None = None) -> dict[int, str]:
    """The answers from before on a waiting job's card, each by its question's place among the card's questions."""
    out: dict[int, str] = {}
    for i, q in enumerate(run.questions):
        with contextlib.suppress(Exception):  # (one that can't be told is asked)
            if (said := answer(run, q, prof, job, looked)) is not None:
                out[i] = said
    return out

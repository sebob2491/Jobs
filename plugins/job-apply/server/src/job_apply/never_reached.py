"""Applications that may never have reached the employer, though the desk or the person took them for sent.

Until version 0.4.81 the desk took the job alerts box beside a posting on Phenom's career sites (many stores' and
restaurants' among them) for the application's review page: it put the person's email in it and said the application was
ready, so the Submit pressed there only signed them up for job alerts. The jobs that happened to are found here in what
this computer kept, for the person to apply to again or to say they went in (the desk's Home: desk.Desk).

A job is named only where what was kept says so. It was sent, or waits for its Submit; no email about it is logged; its
address is a posting's own page on such a site, where an application never is (its steps are at /apply, or on another
system); and
- the desk's record of its Submit (submission.json, in the job's folder) says it was pressed on such a page, and the
  desk hasn't filled the job's real application since (_taken_on); or
- the person marked it applied on the desk ("I submitted it myself") after the desk had called it ready, or theirs to
  send, though none of its passes there had pressed a step on the way (the history's `pages`), which a real
  application's always had.
Nothing is changed by looking, and nothing is asked of any site."""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path
from typing import Any

from . import history
from .ats import detect_ats

# A posting's own page on Phenom's sites: https://<host>/<country>/<language>/job/<its number>, and maybe its title
_POSTING = re.compile(r"https?://[^/?#\s]+/[a-z]{2,6}/[a-z]{2}(?:[-_][a-z]{2})?/job/[^/?#\s]+(?:/[^/?#\s]*)?/?"
                      r"(?:[?#]\S*)?", re.I)
RECORD = "submission.json"  # a Submit press's record, in the job's folder (server.submit_application)
SET_ASIDE = "submission-job-alerts.json"  # and one put right: kept, never held against the next
# The tracker's notes: the person's "I submitted it myself" on the desk; and, on a job named here, their two answers
MARKED = "marked applied in the Job Desk"
AGAIN = "to apply again: the Submit before was a job alerts sign-up's, not the application's"
WENT_IN = "it went in, you said: not one that never reached the employer"


def own_page(url: Any) -> bool:
    """Is this a posting's own page on such a site (never its application's)?"""
    return isinstance(url, str) and _POSTING.fullmatch(url.strip()) is not None \
        and detect_ats(url) in ("phenom", "company_site")


def _pressed_there(events: list[dict[str, Any]], folder: Path) -> bool:
    """Was the desk's Submit for this job pressed on such a page (its record's `page`, or, in one from before that was
    kept, the page after the press), and the job not taken on again since?"""
    try:
        record = json.loads((folder / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(record, dict) or not own_page(record.get("page") or record.get("url")):
        return False
    presses = [i for i, e in enumerate(events)
               if str(e.get("note") or "").startswith(("pressed Submit;", "submitted via "))]
    since = events[presses[-1] + 1:] if presses else []
    return not any(e.get("status") in ("in_progress", "ready_to_submit") for e in since)


def _taken_on(passes: list[dict[str, Any]]) -> bool:
    """Has the desk been in this job's real application? `passes`: the history's lines on it, oldest first. A pass that
    pressed a step was; so was one a later version made (a line keeps its `version` since 0.4.82) that called it ready,
    or theirs to send; and one the person marked applied after such a version's pass, however it stopped, they sent
    themselves."""
    later = False
    for p in passes:
        if p.get("pages") or (p.get("version") and (p.get("outcome") == "ready" or p.get("code") == "your_submit")):
            return True
        if p.get("version") and p.get("outcome") == "marked_applied" and later:
            return True
        later = later or bool(p.get("version")) and type(p.get("pages")) is int
    return False


def _marked_there(job: dict[str, Any], events: list[dict[str, Any]], passes: list[dict[str, Any]]) -> bool:
    """Did the person mark this job applied after the desk called the posting's page its review page? `passes`: the
    history's lines of the passes made at it. One a later version made (it keeps its `version`) never does that."""
    return (job.get("status") == "applied" and any(e.get("note") == MARKED for e in events)
            and not any(p["pages"] or p.get("version") for p in passes)
            and any(p.get("outcome") == "ready" or p.get("code") == "your_submit" for p in passes))


def found(tracker: Any) -> list[dict[str, Any]]:
    """The jobs that may never have reached the employer (see above): each one's number, title, employer and address,
    oldest first. The history is read only for a job that would be named."""
    out: list[dict[str, Any]] = []
    lines: dict[Any, list[dict[str, Any]]] | None = None  # (by the job's number)
    for job in tracker.sent_unheard():
        if not own_page(job.get("url")):
            continue
        events = tracker.events(job["id"])
        if any(e.get("note") in (AGAIN, WENT_IN) for e in events):  # (settled by the person)
            continue
        folder = tracker.job_dir(job["id"], job.get("company") or "", job.get("title") or "")
        pressed = _pressed_there(events, folder)
        if not pressed and not any(e.get("note") == MARKED for e in events):
            continue
        if lines is None:
            lines = {}
            for e in history.read():
                lines.setdefault(e.get("job_id"), []).append(e)
        passes = lines.get(job["id"], [])
        if not _taken_on(passes) and (pressed or _marked_there(
                job, events, [p for p in passes if type(p.get("pages")) is int])):
            out.append({"job_id": job["id"], "title": job.get("title") or "", "company": job.get("company") or "",
                        "url": job["url"]})
    return out


def put_back(tracker: Any, job_id: int) -> None:
    """The person applies to it again: a job not sent, with no day it went in; the old press's record is set aside."""
    folder = Path(tracker.get(job_id, with_description=False)["folder"])
    with contextlib.suppress(OSError):  # (none, for one the person marked; one that won't move stays held against it)
        (folder / RECORD).replace(folder / SET_ASIDE)
    tracker.put_back(job_id, AGAIN)

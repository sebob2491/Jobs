"""Claude's two tools on the Job Desk, as the desk itself does them: jobs handed to it (take: server.desk_apply), and
what it has now (now: server.desk_jobs). Run only in the desk's own process, wherever Claude's is (desk_link).

A job Claude hands over is the person's own, and its Submit stays theirs: it's queued with `submit` off whatever "Submit
for me" says, one the desk has a card for is never touched, and nothing here answers a card, changes a setting or says
yes to anything for the person. What goes back to Claude is short: a posting's words as plain text, and of a card its
need, the desk's own words of why and the labels of what it asks: never an answer, what is in a box, a code, nor the
job's log, whose lines quote what sites say."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlsplit

from . import config, indeed, pipeline, report
from .ats import detect_ats
from .fixtures import REDACTED, scrub_others

if TYPE_CHECKING:
    from .desk import Desk

AT_ONCE = 25  # jobs in one call
READING_SECONDS = 90  # how long one call may spend reading postings: its answer comes before the link gives up on it
TITLE, COMPANY, WHY = 60, 40, 160  # characters of a title, an employer's name and a reason that Claude is given
LABELS, LABEL = 5, 80  # questions of a card, and characters of each
CARDS = 20  # cards told of in one answer
ON_INDEED = "On Indeed: open it there and apply."
NEARBY = "That address is on this computer or its own network, not a job posting."
NOT_WEB = "That isn't a web address."
LATER = "Not read yet: there wasn't time. Hand it over again."
PRIVATE_BOX = "A question kept private: it is on the job's card."
CARD_SAYS = "Its card says why."
SETUP = ("The desk isn't set up yet, so nothing was queued. Open it with open_job_desk(): it asks the person for their "
         "details first.")
# a card the desk has, by its run's status: why a job handed over again is left as it is
_HAS = {"queued": "On the desk already, waiting its turn.", "running": "The desk is filling it now.",
        "needs_you": "On the desk already: its card waits for the person.",
        "ready": "On the desk already, on its review page: it waits for the person's Submit.",
        "failed": "On the desk already, stopped: the person can press Try again on its card.",
        "submitted": "Sent already.", "skipped": "The person skipped it. Undo on the desk puts it back."}
_LOCAL_NAMES = (".localhost", ".localdomain", ".local", ".lan", ".home", ".home.arpa", ".internal", ".intranet",
                ".corp")
# the marks a card's reason quotes a site between, and what's left there
_PAIRS = (("\u201c", "\u201d", "\u2026"), ("(", ")", ""))
# a number of 4 digits or more, however it's spaced (a code, an ID, a phone)
_NUMBER = re.compile(r"\d(?:[ .\-/]?\d){3,}")
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+")


def on_indeed(url: str) -> bool:
    """Is this address on Indeed, by any of its names and however it's written?"""
    try:
        host = (urlsplit(url.strip()).hostname or "").rstrip(".")
    except ValueError:
        return False
    return detect_ats(url.strip()) == "indeed" or any(host == h or host.endswith("." + h) for h in indeed.INDEED_HOSTS)


def nearby(url: str) -> bool:
    """Does this address name this computer or its own network: a name only it knows, or a number that isn't the
    internet's, in any of the ways a browser reads one (127.1, 2130706433)? By what it says: no name is looked up."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").rstrip(".").lower()
    except ValueError:
        return True
    if not host:
        return parts.scheme in ("http", "https", "file")  # (never a mailto: or the like, which names no place)
    number: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        number = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        with contextlib.suppress(OSError, ValueError, UnicodeError):
            number = ipaddress.ip_address(socket.inet_aton(host))
    if number is not None:
        mapped = getattr(number, "ipv4_mapped", None)
        return not (mapped or number).is_global
    return "." not in host or host.endswith(_LOCAL_NAMES)


def _not_read(addresses: list[str]) -> str:
    """Why a posting just read isn't saved, by the addresses it came from and sends the applicant to, or ""."""
    if any(on_indeed(a) for a in addresses):
        return ON_INDEED
    return NEARBY if any(nearby(a) for a in addresses) else ""


def not_set_up() -> bool:
    """Has the person no profile yet, or a first setup whose consents they haven't passed? Asked where no desk runs, so
    that none is started for it (a desk asks Desk.setup_due and Desk._first_run of itself)."""
    from . import desk

    try:
        said = desk._settings_there() or {}
    except (OSError, ValueError):
        said = {}
    if desk.SETUP_CONSENTS in desk._setup_left(said.get("setup_left")):
        return True
    prof, problem = desk.Desk._profile()
    return (said.get("setup_path") not in desk.SETUP_PATHS and not problem and not prof.get("personal.first_name")
            and not prof.get("personal.email"))


def _named(job: dict[str, Any]) -> dict[str, Any]:
    """A job as Claude is told of it: its number, and its title and employer as short plain text."""
    return {"job_id": job["id"], "title": indeed.plain(job.get("title"), TITLE),
            "company": indeed.plain(job.get("company"), COMPANY)}


def _left(desk: Desk, job_id: int) -> str:
    """Why this job is left as it is, or "" where it may be queued: on Indeed, sent, turned down or skipped, with a card
    on the desk, or one a press may have sent before."""
    t = desk.srv.tracker()
    job = t.get(job_id, with_description=False)
    if job is None:
        return "There is no job with that number."
    status = str(job.get("status") or "")
    if why := _not_read([str(a) for a in (job.get("url"), job.get("apply_url")) if a]):
        return why
    if status in pipeline.FINISHED:
        return f"Applied to already (marked {status})."
    if t.marked_not_interested(job_id=job_id, listed=desk.listings) is not None:
        return "The person marked it Not interested."
    if (run := desk.applier.runs.get(job_id)) is not None:
        return _HAS.get(run.status, "On the desk already.")
    if status == "skipped":
        return _HAS["skipped"]
    if desk.applier._press_recorded(job) or t.send_state(job_id) not in ("", "taken"):
        return "It may have been sent before. If the person finds it wasn't, they can press Apply for it on the desk."
    return ""


async def _read(desk: Desk, url: str, until: float) -> dict[str, Any]:
    """One posting read and saved, as the page's Add links does it, within the time left."""
    left = until - time.monotonic()
    if left <= 0:
        return {"error": LATER}
    try:
        return (await asyncio.wait_for(desk.add_links([url], refuse=_not_read), left))[0]
    except (asyncio.TimeoutError, TimeoutError):
        return {"error": LATER}


async def take(desk: Desk, urls: list[str] | None, job_ids: list[int] | None) -> dict[str, Any]:
    """Queue these jobs for the person, each up to its review page and their own Submit. What is left out or couldn't be
    read is said with why. Raises a ValueError, with nothing read or queued, for a call it can't take or a desk not set
    up."""
    from .desk import MAX_LINKS, _web_address

    urls, job_ids = urls or [], job_ids or []
    if not isinstance(urls, list) or not all(isinstance(u, str) for u in urls):
        raise ValueError("urls should be a list of web addresses.")
    if not isinstance(job_ids, list) or not all(type(j) is int for j in job_ids):
        raise ValueError("job_ids should be a list of job numbers.")
    urls, job_ids = list(dict.fromkeys(u.strip() for u in urls)), list(dict.fromkeys(job_ids))
    if not urls and not job_ids:
        raise ValueError("Give the jobs to hand over: urls (posting links) or job_ids.")
    if len(urls) + len(job_ids) > AT_ONCE:
        raise ValueError(f"At most {AT_ONCE} jobs in one call. Nothing was queued: hand them over in parts.")
    desk.refresh_settings()  # (setup finished on another open desk)
    if desk.setup_due() or desk._first_run(*desk._profile()):
        raise ValueError(SETUP)

    left_out: list[dict[str, Any]] = []
    unread: list[dict[str, Any]] = []
    listed: list[str] = []  # (openings on the page's list that aren't saved yet: read already, saved as Apply does)
    ids: list[int] = []
    until, read = time.monotonic() + READING_SECONDS, 0
    for url in urls:
        shown = indeed.plain(url, 200)
        if on_indeed(url):  # (before anything of it is read or saved, or looked up)
            left_out.append({"url": shown, "why": ON_INDEED})
        elif not _web_address(url):
            unread.append({"url": shown, "why": NOT_WEB})
        elif nearby(url):
            unread.append({"url": shown, "why": NEARBY})
        elif desk.unwanted(url) is not None:
            left_out.append({"url": shown, "why": "The person marked it Not interested."})
        elif (job := desk._job_of(url)) is not None:
            ids.append(job["id"])
        elif (item := desk._listing(url)) is not None:
            leads = str((item.get("posting") or {}).get("apply_url") or "")
            if leads and (why := _not_read([leads])):
                left_out.append({"url": shown, "why": why})
            else:
                listed.append(url)
        elif read == MAX_LINKS:
            unread.append({"url": shown, "why": f"Only {MAX_LINKS} new links are read at once. Hand it over again."})
        else:
            read += 1
            said = await _read(desk, url, until)
            if said.get("job_id") is not None:
                ids.append(said["job_id"])
            elif said.get("error") == ON_INDEED:
                left_out.append({"url": shown, "why": ON_INDEED})
            else:
                unread.append({"url": shown, "why": indeed.plain(said.get("error"), WHY)})

    ids = list(dict.fromkeys([*job_ids, *ids]))
    # (made only where the person has said yes to that on the page: Desk.ready_passwords asks it itself)
    password_problem = await desk.ready_passwords(listed, [j for j in ids if not _left(desk, j)])
    # from here to the queue nothing waits, so what the person presses meanwhile is never met half way
    t = desk.srv.tracker()
    going = []
    for job_id in ids:
        if why := _left(desk, job_id):
            job = t.get(job_id, with_description=False)
            left_out.append({**(_named(job) if job is not None else {"job_id": job_id}), "why": why})
        else:
            going.append(job_id)
    notes: dict[str, Any] = {}
    queued, _ = desk.apply(urls=listed, job_ids=going, submit=False, notes=notes, leave=lambda j: _left(desk, j))
    left_out += [{**_named(t.get(job_id, with_description=False)), "why": why} for job_id, why in notes.get("left", [])]
    jobs = [t.get(job_id, with_description=False) for job_id in queued]
    note = ["Nothing was queued." if not queued else
            "Each stops on its review page for the person's own Submit, or sooner if it needs them (see desk_jobs)."]
    if queued and desk.applier.paused:
        note.append("The queue is paused, so none starts until they press Carry on with the queue on the desk.")
    if password_problem:
        note.append(password_problem)
    return {"queued": [_named(job) for job in jobs], "left_out": left_out, "unread": unread,
            "asks": desk.preflight([job["url"] for job in jobs]) if jobs else [], "note": " ".join(note)}


def _without(text: str, opens: str, closes: str, left: str) -> str:
    """`text` with `left` in place of what stands between these marks. Where they don't pair up one after the other (a
    site's words with marks of their own), everything from the first to the last, or to the end, goes."""
    marks = [c for c in text if c in opens + closes]
    if marks == [opens, closes] * (len(marks) // 2):
        return re.sub(f"{re.escape(opens)}[^{re.escape(closes)}]*{re.escape(closes)}", left, text)
    first = min(text.find(c) for c in marks)
    last = text.rfind(closes)
    return text[:first] + left + (text[last + 1:] if marks[-1] == closes and first < last else "")


def _scrubbed(desk: Desk, run: pipeline.Run) -> Callable[[Any], str] | None:
    """Text without the person's details, their answers for this job, its codes and the desk's secrets, as a problem
    report has it, and with no long number; None where the profile can't be read, so there's no telling."""
    try:
        say = report._hiding(report._scrubber(report.report_strings(config.Profile.load())),
                             desk.applier._report_hidden(run))
    except Exception:
        return None

    def scrub(text: Any) -> str:
        return _NUMBER.sub("\u2026", scrub_others(_EMAIL.sub("\u2026", say(text))).replace(REDACTED, "\u2026"))
    return scrub


def _why(desk: Desk, run: pipeline.Run) -> str:
    """Why a card waits, in the desk's own words alone. Its reason may quote the site, whose words can hold what was
    typed there (between quotes or brackets, or after a colon): none of that is passed on."""
    scrub = _scrubbed(desk, run)
    if scrub is None or not run.reason:
        return CARD_SAYS
    text = run.reason
    for opens, closes, left in _PAIRS:
        if opens in text or closes in text:
            text = _without(text, opens, closes, left)
    own, colon, _ = text.partition(": ")
    own = " ".join(own.split()).replace(" .", ".")
    more = f" {CARD_SAYS}" if colon else ""
    return indeed.plain(scrub(own.rstrip(" .") + "." if colon else own), WHY - len(more)) + more


def _asked(desk: Desk, run: pipeline.Run, most: int) -> list[str]:
    """The labels of a card's first questions, as short plain text: never what is in a box, nor a security question's,
    a code's, a password's or an ID number's own words."""
    scrub = _scrubbed(desk, run)
    out = []
    for q in run.questions[:most]:
        private = scrub is None or pipeline._kept_out(q, "", set()) or run.code == "security_questions"
        out.append(PRIVATE_BOX if private or scrub is None else
                   indeed.plain(scrub(q.get("label") or ""), LABEL) or "A box the page doesn't name.")
    return out


def _card(desk: Desk, run: pipeline.Run, most: int = LABELS) -> dict[str, Any]:
    """One job on the desk as Claude is told of it."""
    job = desk.srv.tracker().get(run.job_id, with_description=False) or {"title": run.title, "company": run.company}
    card = _named({**job, "id": run.job_id})
    if run.status in ("needs_you", "failed"):
        card.update(need=run.need or run.status, reason=_why(desk, run))
        if run.questions:
            card["questions"] = _asked(desk, run, most)
            if len(run.questions) > most:
                card["more_questions"] = len(run.questions) - most
    return card


def _sent_today(desk: Desk) -> int:
    today, n = datetime.now().date(), 0
    for job in desk.srv.tracker().sent_jobs():
        with contextlib.suppress(ValueError, TypeError, OverflowError, OSError):
            n += datetime.fromisoformat(str(job["applied_at"])).astimezone().date() == today
    return n


def now(desk: Desk, job_id: int | None = None) -> dict[str, Any]:
    """What is on the desk now, in few words; with a job's number, that job alone."""
    runs = desk.applier.runs
    if job_id is not None:
        run = runs.get(job_id)
        if run is not None:
            card = {**_card(desk, run, AT_ONCE), "status": run.status}
            if run.status == "ready" and run.look_at:  # (what they are may name an answer: how many, alone)
                card["to_look_at_before_submit"] = len(run.look_at)
            return card
        job = desk.srv.tracker().get(job_id, with_description=False)
        if job is None:
            raise ValueError(f"No job with id {job_id}.")
        return {**_named(job), "status": job.get("status"), "note": "The desk has no card for it now."}
    on: dict[str, list[pipeline.Run]] = {}
    for run in list(runs.values()):
        on.setdefault(run.status, []).append(run)
    waiting = [*on.get("needs_you", []), *on.get("failed", [])]
    ready = on.get("ready", [])
    more = max(0, len(waiting) - CARDS) + max(0, len(ready) - CARDS)
    return {"open": True, "filling": [_card(desk, run) for run in on.get("running", [])],
            "waiting_their_turn": len(on.get("queued", [])),
            "needs_you": [_card(desk, run) for run in waiting[:CARDS]],
            "ready": [_card(desk, run) for run in ready[:CARDS]],
            **({"more_not_listed": more} if more else {}),
            **({"paused": True} if desk.applier.paused else {}),
            "sent_today": _sent_today(desk)}

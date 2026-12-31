"""Render a Markdown resume, cover letter or reference list to a print-ready PDF."""

from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
from pathlib import Path

import markdown
from playwright.async_api import Error as PlaywrightError, async_playwright

from . import config
from .browser import UNAVAILABLE_HELP, BrowserUnavailable, launch_attempts

KINDS = ("resume", "cover_letter", "references")
# Each kind's file name after the person's name (<First>_<Last>_References.pdf), and the most pages it may run to
NAMES = {"resume": "Resume", "cover_letter": "Cover_Letter", "references": "References"}
PAGES = {"resume": 2, "cover_letter": 1, "references": 1}

_BASE_CSS = """
@page { size: Letter; margin: 0; }
* { box-sizing: border-box; }
body { margin: 0; color: #1a1a1a; font-family: Calibri, Carlito, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
       -webkit-print-color-adjust: exact; overflow-wrap: anywhere; }
a { color: inherit; text-decoration: none; }
p { margin: 0 0 0.5em; }
ul { margin: 0.15em 0 0.45em; padding-left: 1.15em; }
li { margin: 0.08em 0; }
strong { font-weight: 600; }
"""

_CSS = {
    "resume": _BASE_CSS + """
body { font-size: 10.5pt; line-height: 1.3; padding: 0.55in 0.65in; }
h1 { font-size: 20pt; margin: 0 0 2pt; letter-spacing: 0.3pt; }
h1 + p { margin-bottom: 8pt; color: #444; }
h2 { font-size: 11pt; text-transform: uppercase; letter-spacing: 0.8pt; margin: 10pt 0 4pt;
     padding-bottom: 2pt; border-bottom: 1px solid #999; }
h3 { font-size: 10.5pt; margin: 6pt 0 1pt; }
h3 em { float: right; font-weight: normal; font-style: normal; color: #444; }
h2, h3 { break-after: avoid; }
li, h3 + p { break-inside: avoid; }
""",
    "cover_letter": _BASE_CSS + """
body { font-size: 11pt; line-height: 1.45; padding: 0.9in 1in; }
h1 { font-size: 16pt; margin: 0 0 2pt; }
h1 + p { color: #444; margin-bottom: 18pt; }
p { margin: 0 0 10pt; }
""",
    "references": _BASE_CSS + """
body { font-size: 11pt; line-height: 1.4; padding: 0.9in 1in; }
h1 { font-size: 16pt; margin: 0 0 2pt; }
h1 + p { color: #444; margin-bottom: 16pt; }
h2 { font-size: 12pt; text-transform: uppercase; letter-spacing: 0.8pt; margin: 0 0 10pt;
     padding-bottom: 2pt; border-bottom: 1px solid #999; }
p { margin: 0 0 12pt; break-inside: avoid; }
""",
}


def _plain(text: str) -> str:
    """A value of the person's as Markdown shows it as written: never emphasis, a link or code ("J_Doe", "[x]")."""
    return re.sub(r"([\\`*_\[\]])", r"\\\1", " ".join(str(text).split()))


def _line(text: str) -> str:
    """A line of the person's words as written where it starts a line: never a list's item, a quote or a heading
    ("- coworker", "> manager", "# 1 fan", "1. supervisor")."""
    return re.sub(r"^(?:([-+*>#])|(\d+)([.)]))", lambda m: f"\\{m[1]}" if m[1] else f"{m[2]}\\{m[3]}", text)


def references_markdown(prof: config.Profile) -> str:
    """The person's reference list as render_document lays one out: `# Name`, their contact line, a "References"
    heading, and each of the profile's references: entries (config.Profile.references), its name, then its
    relationship and company, then its phone and email, as the person wrote them, never one added or changed. "" with
    no entries."""
    entries = prof.references()
    if not entries:
        return ""
    name = prof.full_name or "Applicant"
    where = ", ".join(str(p) for p in (prof.get("personal.address.city"), prof.get("personal.address.state")) if p)
    contact = _line(" · ".join(_plain(p) for p in (prof.get("personal.email"), prof.get("personal.phone"), where)
                               if p))
    parts = [f"# {_plain(name)}", contact, "## References"] if contact else [f"# {_plain(name)}", "## References"]
    for entry in entries:
        lines = [f"**{_plain(entry['name'])}**"]
        lines += [_line(between.join(_plain(entry[k]) for k in keys if entry.get(k)))
                  for keys, between in ((("relationship", "company"), ", "), (("phone", "email"), " · "))
                  if any(entry.get(k) for k in keys)]
        parts.append("  \n".join(lines))
    return "\n\n".join(parts) + "\n"


_EXPECTED = re.compile(r"(?i)[(\[]?\s*\b(?:expected|anticipated)\b\s*:?\s*[)\]]?")
_BULLET = re.compile(r"^(?:[-*]\s+|\u2022\s*)")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _when(value: object) -> str:
    """A date of the profile's as a resume says it: "2021-03" as "Mar 2021", "present" as "Present", anything else as
    written."""
    said = " ".join(str("" if value is None else value).split())
    if m := re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", said):
        return f"{_MONTHS[int(m[2]) - 1]} {m[1]}"
    return "Present" if said.lower() == "present" else said


def _span(entry: dict, school: bool = False, finished: bool = False) -> str:
    """An entry's dates. One date alone says which it is: a start is never read as still going. A school under way says
    so, never as ended; nor is a date still to come. An end this year with no month, or this month, may be either: the
    date alone is said, and a school's only where the person said they `finished` it."""
    from .autofill import _PARTIAL_STUDY, entry_dates, is_present, norm, parse_month_year, school_under_way, still_held
    from .profile_setup import _not_ended

    raw_start, raw_end = entry_dates(entry)
    start, end = _when(raw_start), _when(raw_end)
    dated = parse_month_year(raw_end)[1] is not None
    later = school_under_way({"end": raw_end})  # (ends later than now, may, or in a way that can't be read)
    to_come = dated and _not_ended(str(raw_end))
    done = finished and dated and not to_come and not _PARTIAL_STUDY.search(norm(str(raw_end)))
    if school and (school_under_way(entry) and not done or still_held(entry)):
        due = " ".join(_EXPECTED.sub(" ", end).split()).strip(" ,;-")
        if _EXPECTED.search(end) or dated:
            said = f"In progress, expected {due}" if due else "In progress"
        else:  # ("present", no end at all, or words of their own: "did not finish")
            said = "In progress" if not end or is_present(raw_end) else end
        return f"Started {start}, {said[0].lower()}{said[1:]}" if start else said
    if start and end:
        return f"{start} \u2013 {end}"
    if start:
        return f"Started {start}"
    if not end or end == "Present" or later and not to_come:
        return end
    return f"Ends {end}" if later else f"Ended {end}"


def _page(body: str, kind: str, title: str = "") -> str:
    return (
        f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
        f"<style>{_CSS[kind]}</style></head><body>{body}</body></html>"
    )


class NoName(ValueError):
    """No name in the profile: a resume that doesn't say whose it is isn't made."""


def simple_resume_html(prof: config.Profile) -> str:
    """A resume of one or two pages for someone who has none, holding only what the profile says they entered: their
    name and contact details, their jobs with their dates and what they wrote of them, and their schools as the profile
    writes them, so one not finished stays not finished. No summary and no skills, and nothing is added or worded
    better. Built as HTML with every word of theirs escaped, so none of it is markup. "" where there's no job or school
    to list; NoName where the profile has no name to head it with."""
    from .autofill import profile_entries
    from .profile_setup import finished_schools

    def one(value: object) -> str:
        return " ".join(str("" if value is None else value).split())

    def heading(words: str, span: str) -> str:
        return f"<h3>{html.escape(words)}{f' <em>{html.escape(span)}</em>' if span else ''}</h3>"

    jobs, schools = [], []
    for e in profile_entries(prof, "work_history"):
        title = ", ".join(x for x in (one(e.get("title")), one(e.get("company"))) if x)
        if not title:
            continue
        place = one(e.get("location"))
        jobs.append(heading(f"{title}, {place}" if place else title, one(_span(e))))
        said = e.get("description")
        lines = [x for each in (said if isinstance(said, list) else [said])
                 for x in str("" if each is None else each).splitlines()]
        items = "".join(f"<li>{html.escape(x)}</li>" for x in (_BULLET.sub("", one(x)) for x in lines) if x)
        if items:
            jobs.append(f"<ul>{items}</ul>")
    finished = finished_schools(prof)
    for e in profile_entries(prof, "education_history"):
        school = one(e.get("school"))
        if not school:
            continue
        schools.append(heading(school, one(_span(e, school=True, finished=any(e is f for f in finished)))))
        degree, field = one(e.get("degree")), one(e.get("major") or e.get("field"))
        said = ", ".join(x for x in (degree, field) if x) if degree else f"Studied {field}" if field else ""
        if said:
            schools.append(f"<p>{html.escape(said)}</p>")
    if not jobs and not schools:
        return ""
    where = ", ".join(one(p) for p in (prof.get("personal.address.city"), prof.get("personal.address.state")) if p)
    contact = " \u00b7 ".join(one(p) for p in (prof.get("personal.email"), prof.get("personal.phone"), where,
                                               prof.get("personal.linkedin_url")) if p)
    name = one(prof.full_name)
    if not name:
        raise NoName("Your name is missing, and a resume needs it at its top. Add your name first.")
    parts = [f"<h1>{html.escape(name)}</h1>"]
    if contact:
        parts.append(f"<p>{html.escape(contact)}</p>")
    if jobs:
        parts += ["<h2>Work experience</h2>", *jobs]
    if schools:
        parts += ["<h2>Education</h2>", *schools]
    return _page("\n".join(parts), "resume", f"{name} Resume")


# The resume the desk made, and its marks. A mark lives beside the PDF, one a file ever made, named by that file's hash
# (made-resume/<sha256>.json) and holding the hash of the words it was made of, never the words. It is written before
# the file is swapped in, and nothing in it is ever read, changed and written back, so desks making one at once can't
# leave a file without its own. A file is the desk's only while its hash has a mark; anything else is the person's, and
# is never written over. The marks of files since made again stay: another desk may be about to swap that file in.

class StaleResume(RuntimeError):
    """The resume the desk made is older than the profile and couldn't be made again: nothing of it goes out."""


class NoResume(RuntimeError):
    """The profile no longer names the resume the desk made (every job and school was taken out, or the person gave
    their own): there's none of the desk's to send."""


def made_folder() -> Path:
    return config.home() / "made-resume"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def made_of(path: Path) -> str | None:
    """The hash of the words this file was made of, where it's one the desk made, untouched since. None for any other:
    the person's own, or none there. A file or a mark that is there and can't be read says neither, so it raises
    (OSError, ValueError): never taken for the person's."""
    if path.parent.resolve() != made_folder().resolve():
        return None
    try:
        sha = _digest(path.read_bytes())
        mark = json.loads((made_folder() / f"{sha}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    source = mark.get("source") if isinstance(mark, dict) else None
    if not isinstance(source, str) or not source:
        raise ValueError("the made resume's mark can't be read")
    return source


def _named_path(named: object) -> Path | None:
    return config.expand(named.strip()) if isinstance(named, str) and named.strip() else None


def _named_made_of(prof: config.Profile) -> str | None:
    """made_of, for the resume the profile names."""
    path = _named_path(prof.get("documents.resume"))
    return made_of(path) if path is not None else None


def made_current(prof: config.Profile) -> bool:
    """Is documents.resume the very file the desk made, untouched since? One they picked, or changed, is theirs. Raises
    as made_of does."""
    return _named_made_of(prof) is not None


def made_now(prof: config.Profile) -> str:
    """The hash of the words the desk would make their resume of now; "" where it would make none (the profile names
    the person's own, or none, or has no job or school left)."""
    page = simple_resume_html(prof) if made_current(prof) else ""
    return _digest(page.encode("utf-8")) if page else ""


def _keep(pdf: bytes, page: str, began: object) -> Path | None:
    """The printed resume saved and named in the profile, all under the profile's lock: None, with nothing named,
    where documents.resume is no longer what it was when the making began (their own saved meanwhile wins), or what
    was entered has changed since."""
    from . import profile_setup

    with config.PROFILE_LOCK:
        prof = config.Profile.load()
        named = prof.get("documents.resume")
        current = _named_path(named)
        if named != began or current is not None and current.exists() and made_of(current) is None \
                or simple_resume_html(prof) != page:
            return None
        base = profile_setup.made_resume_path(prof)
        target, n = base, 1
        while target.exists() and made_of(target) is None:  # (a file of theirs: never written over)
            n += 1
            target = base.with_name(f"{base.stem}_{n}{base.suffix}")
        target.parent.mkdir(parents=True, exist_ok=True)
        config.write_text_atomic(made_folder() / f"{_digest(pdf)}.json",
                                 json.dumps({"source": _digest(page.encode("utf-8"))}))
        profile_setup._write_bytes_atomic(target, pdf)
        return target if profile_setup.name_resume(target, instead_of=named) else None


async def make_resume(prof: config.Profile, page: str) -> Path | None:
    """The resume of this page (simple_resume_html's) printed, kept and named in the profile. None where the profile
    moved on meanwhile (_keep)."""
    began = prof.get("documents.resume")
    return _keep(await print_pdf(page), page, began)


def _unname() -> None:
    """Every job and school gone: the made resume is no longer the person's. The file is left, and one of theirs stays
    named."""
    from . import profile_setup

    with config.PROFILE_LOCK:
        prof = config.Profile.load()
        if made_current(prof) and not simple_resume_html(prof):
            profile_setup.name_resume(None, instead_of=prof.get("documents.resume"))


async def up_to_date(path: Path) -> Path | None:
    """The file to upload where `path` was asked for: itself, unless it's a resume the desk made from words that have
    changed since, which is made again first. None where the profile names none of the desk's by now: there's nothing
    left to make one of (it's no longer named), or another resume is named. StaleResume where it can't be made, or where
    whether it's old can't be told: nothing old is ever uploaded."""
    try:
        if made_of(path) is None:
            return path  # (the person's own file, or a tailored one)
        for _ in range(3):  # (the profile can change again while it prints)
            prof = config.Profile.load()
            source, page = _named_made_of(prof), simple_resume_html(prof)
            if source is None:
                return None
            if not page:
                _unname()
                return None
            if source == _digest(page.encode("utf-8")):
                return _named_path(prof.get("documents.resume"))
            await make_resume(prof, page)
    except Exception as e:  # (by its kind alone: a resume's words are never in a log or an error)
        logging.getLogger(__name__).warning("couldn't make the simple resume again (%s)", type(e).__name__)
    raise StaleResume("the resume couldn't be made again, so nothing was uploaded")


def _as_written(markdown_text: str) -> str:
    """The text as the person wrote it, not as markup: "<PLC>" stays on the page (an unknown
    tag would vanish), no HTML or script gets in (from a posting copied in, say), "#1 in
    the region" isn't a heading and "24*7" isn't italics. Links in angle brackets stay links."""
    text = re.sub(r"(?s)<!--.*?-->", "", markdown_text)  # a note left in the text isn't part of it
    out = []
    # code spans as they are: Markdown shows their "<" itself
    for i, part in enumerate(re.split(r"(`+[^`]*`+)", text)):
        if i % 2:
            out.append(part)
            continue
        part = re.sub(r"<(?!(?:https?://|mailto:)[^\s<>]+>|[\w.+-]+@[\w-]+(?:\.[\w-]+)+>|br\s*/?>)", "&lt;",
                      part, flags=re.I)
        part = re.sub(r"(?m)^(\s{0,3})#(?=[^#\s])", r"\1\\#", part)
        out.append(re.sub(r"(?<=\w)\*(?=\w)", r"\\*", part))
    return "".join(out)


def to_html(markdown_text: str, kind: str, title: str = "") -> str:
    return _page(markdown.markdown(_as_written(markdown_text), extensions=["sane_lists"]), kind, title)


def count_pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page(?!s)", pdf))


async def print_pdf(page_html: str) -> bytes:
    """HTML as a PDF, printed with a throwaway headless browser."""
    settings = config.Profile.load().settings
    errors = []
    async with async_playwright() as pw:
        for extra in launch_attempts(settings):
            try:
                browser = await pw.chromium.launch(headless=True, **extra)
                break
            except PlaywrightError as e:
                errors.append(f"{extra or 'bundled chromium'}: {str(e).splitlines()[0]}")
        else:
            raise BrowserUnavailable(UNAVAILABLE_HELP + " | ".join(errors))
        try:
            # the page is the resume and nothing else: no script runs and nothing is fetched
            page = await browser.new_page(java_script_enabled=False)
            await page.route("**/*", lambda route: route.abort())
            await page.set_content(page_html, wait_until="load")
            return await page.pdf(format="Letter", print_background=True, prefer_css_page_size=True)
        finally:
            await browser.close()


async def render_pdf(page_html: str, dest: Path) -> int:
    """Print HTML to `dest`; returns the page count."""
    pdf = await print_pdf(page_html)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # written whole or not at all: a full disk mustn't leave a cut-off PDF under the real name,
    # where it would be taken for the finished resume and uploaded
    part = dest.with_name(dest.name + ".part")
    try:
        part.write_bytes(pdf)
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return count_pages(pdf)

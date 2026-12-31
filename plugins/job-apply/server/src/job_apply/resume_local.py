"""What a resume states, read on this computer alone: no key, no network, and not a word of it in any log.

`read(path)` takes a PDF (pypdf) or a Word document (its own XML) and returns a draft in the shape
profile_setup.clean_draft returns, which the setup window puts into its empty boxes for the person to check. It writes
down only what the resume says. Where it can't tell (two phones, two towns, which of two words is the job's title, the
level of a degree that isn't plainly finished) the box stays empty, and it never says whether a degree was finished:
that is the person's answer."""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from . import places, profile_setup

PAGES_MOST = 12
CHARS_MOST = 200_000
SECONDS_MOST = 5.0
LINES_MOST = 3_000
PART_MOST = 800  # the lines read of one part of a resume (its jobs, its schools)
LINE_MOST = 300  # characters: a longer line is cut before any pattern sees it, and marked as cut
CUT = "…"
XML_MOST = 8 * 1024 * 1024  # a Word file's parts, unpacked: more than this isn't a resume
XML_PIECE = 64 * 1024

TYPE_INSTEAD = " Type your details below."
NO_TEXT = ("The desk found no words in that file. It may be a picture or a scan. Pick a Word file, or a PDF you can "
           "select text in." + TYPE_INSTEAD)
TOO_BIG = "That file is too big for the desk to read." + TYPE_INSTEAD
TOO_LONG = f"That resume is longer than the desk reads ({PAGES_MOST} pages at most)." + TYPE_INSTEAD
TOO_SLOW = "Reading that file took too long, so the desk stopped." + TYPE_INSTEAD
LOCKED = "That PDF asks for a password, so the desk can't read it." + TYPE_INSTEAD
UNREADABLE = "The desk couldn't read that file." + TYPE_INSTEAD

# (pypdf's warnings can quote the file it is reading: they go nowhere)
_PDF_LOG = logging.getLogger("pypdf")
_PDF_LOG.addHandler(logging.NullHandler())
_PDF_LOG.propagate = False


class ReadError(ValueError):
    """Why the resume couldn't be read, in words for the person (never any of the file's)."""


# ------------------------------------------------------------------ the file's lines
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_HEADER_PART = re.compile(r"word/header\d{0,4}\.xml")
# ("Page 2 of 2")
_PAGE_LINE = re.compile(r"\W{0,3}(?:page\s{0,3})?\d{1,2}(?:\s{0,3}(?:of|/)\s{0,3}\d{1,2})?\W{0,3}", re.I)
_ODD_SPACES = str.maketrans({**{c: " " for c in map(chr, (0xa0, *range(0x2000, 0x200b), 0x202f))}, "\u200b": None})


def _paragraph(p: ET.Element) -> str:
    """One paragraph's words (a text box inside it is read as paragraphs of its own), a list item marked as one."""
    said: list[str] = []

    def walk(el: ET.Element) -> None:
        for child in el:
            if child.tag in (_W + "txbxContent", _FALLBACK):
                continue
            if child.tag == _W + "t":
                said.append(child.text or "")
            elif child.tag == _W + "tab" and el.tag == _W + "r":  # (not a tab stop's definition)
                said.append("\t")
            elif child.tag in (_W + "br", _W + "cr"):
                said.append("\n")
            else:
                walk(child)

    walk(p)
    text = "".join(said)
    style = p.find(f"{_W}pPr/{_W}pStyle")
    listed = p.find(f"{_W}pPr/{_W}numPr") is not None \
        or style is not None and "list" in (style.get(_W + "val") or "").lower()
    return f"• {text}" if listed and text.strip() else text


def _inside(el: ET.Element, tag: str) -> list[ET.Element]:
    """The elements of a tag under `el`, not those inside one another, and never a Fallback's copy."""
    found: list[ET.Element] = []
    for child in el:
        if child.tag == tag:
            found.append(child)
        elif child.tag != _FALLBACK:
            found += _inside(child, tag)
    return found


def _blocks(el: ET.Element) -> list[str]:
    """The lines of a part of the document, in order. A table's row is one line, its cells a tab apart, only where no
    cell holds more than one paragraph (dates beside a job). A table used to lay the page out (a side column) is read
    cell by cell, so one column's words never run into the other's."""
    lines: list[str] = []
    for child in el:
        if child.tag == _W + "p":
            lines += _paragraph(child).split("\n")
            for box in _inside(child, _W + "txbxContent"):
                lines += _blocks(box)
        elif child.tag == _W + "tbl":
            rows = [[_blocks(cell) for cell in _inside(row, _W + "tc")] for row in _inside(child, _W + "tr")]
            plain = all(sum(1 for x in cell if x.strip()) <= 1 for row in rows for cell in row)
            for row in rows:
                if plain:
                    lines.append("\t".join(x for cell in row for x in cell if x.strip()))
                else:
                    for cell in row:
                        lines += [*cell, ""]
        elif child.tag != _FALLBACK:
            lines += _blocks(child)
    return lines


def _docx_lines(raw: bytes, until: float) -> tuple[list[str], list[str]]:
    """The lines of a Word document's page headers, and its body's. (Its footers are left out: whose details stand
    there isn't plain.)"""
    with zipfile.ZipFile(BytesIO(raw)) as z:
        parts = [n for n in z.namelist() if _HEADER_PART.fullmatch(n)]
        parts.sort()
        if sum(z.getinfo(n).file_size for n in [*parts, "word/document.xml"]) > XML_MOST:
            raise ReadError(TOO_BIG)

        def lines(name: str) -> list[str]:
            # (read as the UTF-8 every program writes, whatever it says of itself: a part in another encoding could
            # hide a document type, and its entities, from the look for one)
            try:
                xml = z.read(name).decode("utf-8-sig")
            except UnicodeDecodeError:
                raise ReadError(UNREADABLE) from None
            if "\0" in xml or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
                raise ReadError(UNREADABLE)
            # (a piece at a time: nothing else of the desk's runs while the parser is at one)
            parser = ET.XMLParser()
            for at in range(0, len(xml), XML_PIECE):
                if time.monotonic() > until:
                    raise ReadError(TOO_SLOW)
                parser.feed(xml[at:at + XML_PIECE])
            return _blocks(parser.close())

        heads: list[str] = []
        for name in parts:  # (a first page's header and the others' often say the same)
            heads += [x for x in lines(name) if x.strip() and x not in heads]
        return heads, lines("word/document.xml")


def _pdf_lines(raw: bytes, until: float) -> list[str]:
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(raw))
    if reader.is_encrypted and not reader.decrypt(""):
        raise ReadError(LOCKED)
    if len(reader.pages) > PAGES_MOST:
        raise ReadError(TOO_LONG)
    lines: list[str] = []
    said = 0
    for page in reader.pages:
        if time.monotonic() > until:
            raise ReadError(TOO_SLOW)
        text = page.extract_text() or ""
        said += len(text)
        if said > CHARS_MOST:
            raise ReadError(TOO_LONG)
        lines += text.split("\n")
    return lines


def _lines(path: Path, until: float) -> tuple[list[str], list[str]]:
    raw = path.read_bytes()
    if len(raw) > profile_setup.RESUME_MOST:
        raise ReadError(TOO_BIG)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        heads: list[str] = []
        body = _pdf_lines(raw, until)
    elif suffix == ".docx":
        heads, body = _docx_lines(raw, until)
    else:
        raise ReadError("The desk reads a PDF or a Word (.docx) resume." + TYPE_INSTEAD)

    def tidy(lines: list[str]) -> list[str]:
        out = [x.translate(_ODD_SPACES).strip() for x in lines]
        return [x for x in out if x]

    heads, body = tidy(heads), tidy(body)
    total = sum(map(len, heads + body))
    if total > CHARS_MOST or len(heads) + len(body) > LINES_MOST:
        raise ReadError(TOO_LONG)
    if total < 20:
        raise ReadError(NO_TEXT)

    def cut(lines: list[str]) -> list[str]:
        out = [x if len(x) <= LINE_MOST else f"{x[:LINE_MOST].rpartition(' ')[0]} {CUT}" for x in lines]
        return [x for x in out if not _PAGE_LINE.fullmatch(x)]

    return cut(heads), cut(body)


# ------------------------------------------------------------------ dates and parts of a line
# Every pattern here is tried on lines a stranger's file may hold, and a thread can't stop one that is stuck (Python's
# `re` holds the whole desk meanwhile). So no repeat is without a bound where it could start at every place in a line,
# and none holds a repeat that can match nothing; and _lines cuts each line to LINE_MOST before any pattern sees it.
# Each is a name of this module, for tests/test_resume_local.py to try them all.
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|spring|summer|fall|winter)")
_DAY = r"[0-3]?\d(?:st|nd|rd|th)?"
_ONE = (rf"(?:(?:{_DAY}\s{{1,3}})?\b{_MONTH}\b\.?,?\s{{0,3}}(?:{_DAY},?\s{{1,3}})?(?:'?(?:19|20)\d\d|['’]\d\d)(?!\d)|"
        r"(?:19|20)\d\d[./\-](?:0[1-9]|1[0-2])(?:[./\-][0-3]\d)?(?!\d)|"
        r"(?:0?[1-9]|1[0-2])/[0-3]?\d/(?:19|20)\d\d|(?:0?[1-9]|1[0-2])\s{0,3}[/.]\s{0,3}(?:19|20)\d\d|"
        r"(?:0?[1-9]|1[0-2])-(?:19|20)\d\d(?!\d)|"
        r"(?:0?[1-9]|1[0-2])/\d\d(?!\d)|(?<![\d$])(?:19|20)\d\d(?![\d%]))")
_NOW = r"(?:present|current(?:ly)?|now|today)\b"
_BETWEEN = r"\s{0,4}(?:[\-–—]{1,3}|\bto\b:?|\buntil\b|\bthrough\b)\s{0,4}"
_RANGE = re.compile(rf"(?:\bfrom\b:?\s{{1,3}})?\(?(?<![\w/])({_ONE})(?:{_BETWEEN}({_ONE}|{_NOW})|\s{{1,3}}(to date)\b)"
                    r"\s{0,4}\)?", re.I)
# "Jan - Mar 2020": the year said once
_ONE_YEAR = re.compile(rf"\(?\b({_MONTH})\.?{_BETWEEN}({_MONTH})\.?,?\s{{1,3}}((?:19|20)\d\d)(?!\d)\)?", re.I)
_SINCE = re.compile(rf"\(?\bsince\s{{1,3}}({_ONE})\)?", re.I)
_OPEN = re.compile(rf"(?<![\w/])({_ONE})\s{{0,4}}[\-–—]{{1,3}}\s{{0,4}}\)?$", re.I)  # ("January 2022 -")
_SINGLE = re.compile(rf"\(?(?<![\w/])({_ONE})(?!\w)\)?", re.I)
_LONE_FIRST = re.compile(rf"^({_ONE})(?:\t{{1,9}}|\s{{2,9}}|\s{{0,4}}[|:,]\s{{0,4}})(?=\S)", re.I)
_LONE_LAST = re.compile(rf"(?:[\t|,(]|\s[\-–—]|\s{{2}})\s{{0,4}}({_ONE})\)?$", re.I)
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_NOW_SAID = re.compile(_NOW + "|to date")
_YEAR = re.compile(r"(?:19|20)\d\d")
_SHORT_YEAR = re.compile(r"['’](\d\d)$")
_WORD_MONTH = re.compile(rf"(?:{_DAY}\s{{1,3}})?([a-z]{{3}})")
_ISO = re.compile(r"((?:19|20)\d\d)[./\-](\d\d)(?:[./\-]\d\d)?$")
_NUMBERS = re.compile(r"(\d{1,2})(?:\s{0,3}[/.]\s{0,3}\d{1,2})?\s{0,3}[/.\-]\s{0,3}((?:19|20)\d\d|\d\d)$")


def _whole_year(yy: str) -> str:
    return ("20" if int(yy) <= date.today().year % 100 + 8 else "19") + yy


def _date(said: str) -> str:
    """A date as the form writes it: "2021-03", "2021" (a year, or a season of one) or "present"."""
    said = said.strip().lower()
    if _NOW_SAID.fullmatch(said):
        return "present"
    if iso := _ISO.match(said):
        return f"{iso[1]}-{iso[2]}"
    found = _YEAR.search(said)
    short = _SHORT_YEAR.search(said)
    year = found.group() if found else _whole_year(short[1]) if short else ""
    word = _WORD_MONTH.match(said)
    if year and word:
        month = _MONTHS.get(word[1])
        return f"{year}-{month:02d}" if month else year
    if numbers := _NUMBERS.match(said):
        yy = numbers[2] if len(numbers[2]) == 4 else _whole_year(numbers[2])
        return f"{yy}-{int(numbers[1]):02d}"
    return year


def _span(line: str) -> tuple[str, str, int, int] | None:
    """The time a line gives a job or a school (its start, its end, and where in the line it stands): two dates, "since
    2021", or two months of one year. None where it gives none, or one that ends before it starts."""
    if found := _RANGE.search(line):
        start, end = _date(found[1]), _date(found[2] or found[3])
    elif found := _ONE_YEAR.search(line):
        start, end = _date(f"{found[1]} {found[3]}"), _date(f"{found[2]} {found[3]}")
    elif found := _SINCE.search(line):
        start, end = _date(found[1]), "present"
    else:
        return None
    if end != "present" and end[:min(len(start), len(end))] < start[:min(len(start), len(end))]:
        start = end = ""
    return start, end, found.start(), found.end()


def _lone_date(said: str) -> str:
    """A date alone. "2010-12" may be a December or the years 2010 to 2012: then the year isn't said either."""
    if (iso := _ISO.match(said.strip())) and int(iso[2]) > int(iso[1][2:]) and int(iso[2]) > 9:
        return ""
    return _date(said)


def _undated(line: str) -> str:
    """A line with its dates taken out (a tab where each stood)."""
    for pattern in (_RANGE, _ONE_YEAR, _SINCE, _SINGLE):
        line = pattern.sub("\t", line)
    return line


_US = "|".join(places.US_STATES)
_STATE_NAMES = "|".join(sorted(places.US_STATES.values(), key=len, reverse=True))
_STATE_CODES = {name.casefold(): code for code, name in places.US_STATES.items()}
_CITY = r"[A-Z][A-Za-z.'’\-]{1,30}(?: [A-Z][A-Za-z.'’\-]{1,30}){0,2}"
# "Mesa, AZ 85204", "Laveen, Arizona", and with no comma before the state's letters "Peoria AZ, 85345", "Mesa AZ"
_PLACE = re.compile(rf"\b({_CITY}),\s{{0,4}}((?:{_US})\b|(?i:{_STATE_NAMES})\b)\.?"
                    rf"(?:,?\s{{1,4}}(\d{{5}})(?!\d)(?:-\d{{4}})?)?|"
                    rf"\b({_CITY}) ((?:{_US}))\b(?:,?\s{{1,4}}(\d{{5}})(?!\d)(?:-\d{{4}})?)?")
# The state is the whole of what stands there: "Cook, Texas Roadhouse" and "Baker, LA Fitness" name employers
_PLACE_ENDS = re.compile(r"\s{0,4}(?:$|[,;|•·●▪()\t–—]|-\s|\d)")
_STATE_ALONE = re.compile(rf"(?:{_US}|(?i:{_STATE_NAMES}))\.?")
_STREET = re.compile(r"\b(\d{1,6}(?:\s{1,3}[NSEW]\.?)?\s{1,3}[A-Z0-9][\w.' ]{0,40}?\s(?i:st(?:reet)?|ave(?:nue)?|rd|"
                     r"road|dr(?:ive)?|ln|lane|blvd|boulevard|way|ct|court|pl(?:ace)?|cir(?:cle)?|pkwy|parkway|trl|"
                     r"trail|ter(?:race)?|loop|hwy)\b\.?(?:,?\s{0,3}(?i:apt|unit|ste|suite|#)\.?\s{0,3}#?\w{1,8})?)")
_EMAIL = re.compile(r"(?<![\w.+\-])[\w.+\-]{1,64}@(?:[\w\-]{1,63}\.){1,5}[A-Za-z]{2,24}(?![\w\-@])")
_PHONE = re.compile(r"(?<![\d\w])(?:\+?1[\s.\-]?)?\(?([2-9]\d\d)\)?[\s.\-]{0,3}(\d{3})[\s.\-]{0,3}(\d{4})(?!\d)"
                    r"(?!\s{0,3}(?:x|ext)\b)")
_LINK = re.compile(r"(?<![\w.])(?:https?://|www\.)\S{1,200}|"
                   r"(?<![\w.@])[\w\-]{1,60}\.(?:com|org|net|io|me|dev)(?:/\S{0,200})?", re.I)
_BULLET = re.compile(r"^\s{0,9}(?:[•●▪◦‣·∙■□➢►✓❖\uf0a7\uf0b7*]|[o\-–](?=\s))\s{0,9}")
_APART = re.compile(r"\s{0,3}[|•·●▪◦]\s{0,3}|\t{1,9}|\s{3,9}|\s{1,3}[–—\-]\s{1,3}|\s{0,3}[–—]\s{0,3}|"
                    r"\s{1,3}(?:at|@)\s{1,3}")
_THROUGH = re.compile(r"\s\((?:through|via|at|with|for)\s", re.I)  # ("Server (through Example Staffing)")
_TOWN_STARTS = re.compile(r"[ \-](?=[A-Z])")
_OF = re.compile(r"\bof\s$", re.I)  # ("City of" Mesa)
_EMPTY_BRACKETS = re.compile(r"\(\s{0,9}\)")
_SPACES = re.compile(r"\s+")


def _known_town(city: str, state: str) -> bool:
    found, _why = places.town(city, state)
    return found is not None and found.name.casefold() == city.casefold()  # (the whole of it, nothing over)


def _a_town(said: str) -> bool:
    """Whether the words are a town of the desk's own list, its state unsaid ("Example University, Tempe")."""
    return bool(places.known().get(places.norm(said)))


def _town_of(said: str, state: str) -> int | None:
    """Where the town starts in what stands before a state ("Saguaro Grill Phoenix", and Indeed's own
    "Example Logistics-Tolleson"): the longest run at its end that is a town the desk knows, or None ("Cook, Texas":
    no town, whatever stands before the state)."""
    starts = [0, *(m.end() for m in _TOWN_STARTS.finditer(said))]
    return next((at for at in starts if _known_town(said[at:], state)), None)


def _unplace(line: str) -> tuple[str, str]:
    """A line without the town in it, and the town ("Chandler, AZ"). Left whole where it can't be told where the
    town starts."""
    for found in _PLACE.finditer(line):
        city, state = (found[1], found[2]) if found[1] else (found[4], found[5])
        at = _town_of(city, state)
        # (with no comma before it, "Chandler AZ Grill", the state must be the last of it)
        if at is None or not _PLACE_ENDS.match(line, found.end()) \
                and (len(state) > 2 or bool(found[4]) or _ROLE.search(city[at:])):
            continue
        start = found.start() + at
        if _OF.search(line[:start]):  # ("City of Mesa, AZ" works for the city: the town is the name's too)
            start = found.start() + len(city)
        rest = _EMPTY_BRACKETS.sub(" ", line[:start] + "\t" + line[found.end():])
        return rest.strip(" ,|–—-\t"), f"{city[at:]}, {state}"
    return line, ""


def _unwrapped(part: str) -> str:
    """A part of a line without what only sets it apart: a bracket stays where its other half does too."""
    part = part.strip(" ,;|–—-\t·•")
    if part.startswith("(") and part.endswith(")") and part.count("(") == 1:
        return part[1:-1].strip()
    if part.count("(") != part.count(")"):
        part = part.strip("() ")
    return part


def _parts(line: str) -> list[str]:
    line = _THROUGH.sub("\t", line)
    return [p for x in _APART.split(line) if (p := _unwrapped(x))]


# ------------------------------------------------------------------ sections
_HEADS = {
    "jobs": r"(?:(?:professional|work|relevant|related|employment|career|job|other|additional|recent|previous)"
            r"\s{1,4}){0,3}"
            r"(?:experience|history|employment)(?:\s{1,4}history)?|work|jobs?|positions held|where i(?:'|’)?ve worked|"
            r"military (?:service|experience)",
    "schools": r"education(?:al background)?(?:\s{0,4}(?:and|&|/)\s{0,4}(?:training|certifications?|certificates))?|"
               r"academic (?:background|history)|schooling|schools?",
    "contact": r"(?:my )?contact(?: info(?:rmation)?| details| me)?|personal (?:details|information|info)",
    # (other people's details: a phone or an email there is never the person's)
    "references": r"(?:(?:professional|personal|character|work|job|business)\s{1,4})?"
                  r"(?:references?|referees|recommendations?)"
                  r"(?:\s{1,4}(?:available|upon|on|by|request|furnished|provided|list|contacts?)){0,4}|"
                  r"(?:in case of )?emergency(?: contacts?)?(?: info(?:rmation)?| details| person)?|next of kin|"
                  r"supervisors?|people who know me|family|spouse|parents?|guardians?",
    "other": r"(?:(?:technical|key|core|professional|other|additional|career|my|relevant|computer|community|special)"
             r"\s{1,4}){0,3}(?:skills?|summary|"
             r"objective|profile|certifications?|certificates|licen[sc]es?|awards?|volunteer(?:ing| experience| work)?|"
             r"projects|languages?|interests|hobbies|competencies|qualifications|activities|about(?: me)?|"
             r"accomplishments|achievements|training|hono[u]?rs|availability|strengths|leadership|"
             r"memberships?|affiliations|publications|overview|highlights|courses?(?:work)?|goals?|"
             r"abilities|expertise)(?:\s{0,4}(?:and|&|/)\s{0,4}\w{1,30}){0,2}|community (?:service|involvement)",
}
_HEAD = {k: re.compile(rf"^\W{{0,30}}(?:{v})\W{{0,3}}(?:continued|cont\W?d?)?\W{{0,30}}$", re.I)
         for k, v in _HEADS.items()}
_SPACED = re.compile(r"(?<=\b\w) (?=\w\b)")  # ("E X P E R I E N C E")


def _head_of(line: str) -> str:
    if len(line) > 80:
        return ""
    spaced = _SPACED.sub("", line)
    return next((k for k, head in _HEAD.items() if head.match(line) or head.match(spaced)), "")


# ("Emergency contact: Casey Example 602-555-0199": what follows is theirs too, up to the next heading)
_SOMEBODYS_PART = re.compile(r"^\W{0,9}(?:(?:professional |personal |character )?references?|emergency contacts?|"
                             r"next of kin|in case of emergency)\b\s{0,3}[:\-–—(]", re.I)


def _sections(lines: list[str]) -> tuple[dict[str, list[str]], list[tuple[bool, list[str]]]]:
    """The resume's parts by their headings, and each part under a heading for contact details by itself, with whether
    it stands after another part's lines ("Contact:" under a job is the employer's, unless it says otherwise)."""
    contacts: list[tuple[bool, list[str]]] = []
    out: dict[str, list[str]] = {k: [] for k in ("top", *_HEADS)}
    at = "top"
    for line in lines:
        head = _head_of(line) or ("references" if _SOMEBODYS_PART.match(line) else "")
        # ("Contact" under the references is about one of them)
        if head and not (head == "contact" and at == "references"):
            at = head
            if head == "contact":
                contacts.append((any(out[k] for k in out if k not in ("top", "contact")), []))
        elif not head and len(out[at]) < PART_MOST:
            out[at].append(line)
            if at == "contact":
                contacts[-1][1].append(line)
    return out, contacts


# ------------------------------------------------------------------ the person
_ROLE = re.compile(
    r"\b(technician|tech|manager|associate|cashier|clerk|specialist|engineer|operator|assistant|supervisor|lead|"
    r"driver|server|cook|crew|barista|stocker|analyst|coordinator|representative|rep|agent|member|worker|attendant|"
    r"host(?:ess)?|bartender|janitor|custodian|housekeeper|mechanic|electrician|welder|assembler|packer|picker|"
    r"handler|loader|laborer|helper|guard|officer|nurse|aide|cna|teacher|tutor|intern|developer|designer|"
    r"administrator|director|consultant|accountant|bookkeeper|receptionist|secretary|installer|inspector|tester|"
    r"machinist|planner|buyer|recruiter|generalist|dishwasher|busser|baker|butcher|sales(?:person|man|woman)?|"
    r"shopper|trainer|foreman|caregiver|landscaper|porter|busperson|apprentice|lifeguard|courier|selector|"
    r"chef|teller|painter|plumber|carpenter|valet|dealer|sorter|merchandiser|nanny|sitter|volunteer|owner|"
    r"president|chief|partner|fellow|instructor|advisor|adviser|teammate|artist|expert|ambassador|runner|processor|"
    r"dispatcher|scheduler|fabricator|expeditor|detailer|groomer|cleaner|mover|steward|concierge|trainee|counselor|"
    r"programmer|architect|scientist|researcher|writer|editor|photographer|phlebotomist|therapist|scribe|hand|"
    r"laborer|tradesman|journeyman|maintainer|superintendent|controller|coach|usher|greeter|bagger|roofer|"
    r"framer|drywaller|gardener|farmworker|sergeant|corporal)s?\b", re.I)
_SCHOOL_WORD = re.compile(r"\b(university|college|school|institute|academy|polytechnic|seminary|"
                          r"job corps|(?:skills?|technical|career|vocational|education|learning) center)\b", re.I)
# Words that are never a person's name: a line with one is a headline, a skill or a label
_NOT_A_NAME = re.compile(
    r"\b(?:resume|curriculum|vitae|cv|page|objective|summary|llc|inc|street|avenue|phone|email|address|career|"
    r"overview|profile|profession\w{0,4}|certifi\w{0,7}|licen[sc]\w{0,4}|bilingual|spanish|english|french|customer|"
    r"service|services|client|experienced?|skill\w{0,3}|dedicated|motivated|reliable|dependable|hard|hardworking|"
    r"friendly|working|work|worker|person|people|team|open|available|availability|seeking|looking|immediate|"
    r"immediately|entry|level|senior|junior|full|part|time|shift|night|day|weekend|forklift|warehouse|retail|food|"
    r"kitchen|restaurant|store|sales|office|administrative|administration|management|operations|logistics|"
    r"manufacturing|maintenance|production|quality|safety|security|clean|cleaning|record|background|"
    r"authorized|citizen|veteran|army|navy|marine|force|degree|diploma|student|graduate|school|college|references?|"
    r"contact|details|information|about|me|my|the|and|for|with|of|in|to|is|new|personal|qualifications|"
    r"highlights|education|history|application|cover|letter|confidential|updated|available|now|trade|general|"
    r"labor|construction|industrial|mechanical|electrical|electronics?|equipment|semiconductor|microelectronics|"
    r"technology|technologies|technical|engineering|science|computer|information|data|network|software|hardware|"
    r"support|help|desk|business|finance|financial|accounting|marketing|human|resources|health|healthcare|medical|"
    r"nursing|care|child|home|pet|delivery|driving|truck|heavy|machine|process|project|program|product|planning|"
    r"culinary|hospitality|housekeeping|janitorial|landscaping|welding|automotive|aviation|hvac|solar|"
    r"communication|leadership|problem|solver|solving|fast|learner|quick|self|starter|results|driven|detail|"
    r"oriented|multi|tasking|cash|handling|register|front|end|back|united|states|usa|arizona|nevada|"
    r"microsoft|excel|osha|cpr|cdl|first|aid|card|handler|class|main|mobile|cell|tel|fax|linkedin|website|portfolio|"
    r"emergency|supervisor|reference|next|kin|mr|mrs)\b", re.I)
_AFTER_NAME = re.compile(
    r"(?:,\s{0,3}|\s{1,3})(?:(?:jr|sr|ii|iii|iv|esq|cna|rn|lpn|lvn|bsn|msn|pmp|mba|phd|ph\.d|cpa|dds|dvm|emt|eit|jd|pe|"
    r"m\.d|d\.o|r\.n|b\.s|m\.s|m\.a|b\.a|a\.a\.s)\.?|shrm-?\w{0,3})$|,\s{0,3}(?:md|do|ma|ms|ba|bs|aas|cdl|pa-c|np)\.?$",
    re.I)
_NAME_LABEL = re.compile(r"^(?:(?:full )?name(?:\s{0,3}[:\t]|\s)|(?:candidate|applicant)(?:['’]?s)?(?: name)?"
                         r"\s{0,3}[:\t])\s{0,3}", re.I)
_APPLICANT = re.compile(r"^(?:candidate|applicant)\b", re.I)  # (a label that says whose resume it is)
_BEFORE_NAME = re.compile(r"^(?:dr|mr|mrs|ms|miss|mx|prof|professor|rev|reverend|sgt|sir|madam)\b\.?\s{1,3}", re.I)
_BESIDE_NAME = re.compile(r"\s{0,3}\([A-Za-z/'’ .\-]{1,30}\)$")  # ("(Chris)", "(she/her)")
_NAME_WORD = r"[^\W\d_]+(?:[.'’\-]+[^\W\d_]+)*[.'’\-]*"
_NAME = re.compile(rf"{_NAME_WORD}(?: {_NAME_WORD})*")
_INITIALS = re.compile(r"(?:[A-Z]\.?-?){1,3}")
# A word for somebody else: a phone, an email or a town there, or after it, isn't the person's
_SOMEBODY = re.compile(
    r"\b(?:references?|referred|referral|referee|recommend\w{0,8}|emergency|next of kin|contact person|"
    r"(?:spouse|husband|wife|partner|mother|father|mom|dad|parent|guardian|brother|sister|son|daughter|friend|"
    r"neighbou?r|relative)s?\b|"
    r"in case of|supervised by|report(?:s|ed|ing) to|c/o|on behalf of|"
    r"(?:supervisor|manager|boss|foreman|teacher|coach|pastor|counselor|instructor|lead|director|owner|landlord|"
    r"employer|company|store|school|agency|recruiter|agent|office)\s{0,3}(?:name|phone|number|contact|email)?\s{0,3}:)",
    re.I)
_THEIR_ROLE = re.compile(r"\b(?:supervisor|manager|boss|foreman|teacher|coach|pastor|counselor|instructor|director|"
                         r"owner|coworker|co-worker|colleague|recruiter|agent|fax)\b", re.I)
_ELSEWHERE = re.compile(r"\b(?:relocat\w{0,5}|willing|moving|move|formerly|previous\w{0,2}|former|seeking|looking|"
                        r"open to|near|until|from|birth|born|desired|preferred|target)\b", re.I)
_ADDRESS_LABEL = re.compile(r"\b(?:home|mailing|current|street|permanent|my)?\s{0,2}(?:address|location|residence|city|"
                            r"lives? in|living in|based in|resid\w{2,4} in)\b\s{0,2}:?|"
                            r"\b(?:phone|cell|mobile|telephone|tel|email|e-mail|home|contact|zip(?: code)?|linkedin|"
                            r"website|portfolio)\b\s{0,2}:?|\b(?:USA|U\.S\.A\.?|United States)$", re.I)


def _cased(word: str) -> str:
    """A word of a name written all in capitals, as a name is written."""
    if word != word.upper() or len(word) < 2:
        return word
    said = word.title()
    return "Mc" + said[2:].title() if said.startswith("Mc") and len(said) > 3 else said


def _name_said(line: str) -> list[str]:
    """The words of the name a line may be (two to five of them), or none. Not yet whether it is plain."""
    said = _APART.split(_NAME_LABEL.sub("", line.strip()))[0].strip(" ,")
    if len(said) > 50 or _head_of(line) or _LINK.search(said) or "@" in said:
        return []
    said = _BESIDE_NAME.sub("", said)
    said = _BEFORE_NAME.sub("", said)
    while (cut := _AFTER_NAME.sub("", said).strip(" ,")) != said:
        said = cut
    words = said.split()
    if not 2 <= len(words) <= 5 or not _NAME.fullmatch(" ".join(words)):
        return []
    if not all(w[0].isupper() or w.lower() == w and len(w) <= 3 for w in words) \
            or not words[0][0].isupper() or not words[-1][0].isupper():
        return []
    if _NOT_A_NAME.search(said) or _SCHOOL_WORD.search(said) or _PLACE.search(said):
        return []
    return [] if _STATE_ALONE.fullmatch(words[-1]) and _known_town(" ".join(words[:-1]), words[-1]) else words


def _names(lines: list[str]) -> list[tuple[str, ...]]:
    """The names a part's first lines may be. Past a line the desk can't place (no name it can read, no headline, no
    way to reach someone) none is looked for: that line may be the name."""
    out: list[tuple[str, ...]] = []
    for line in lines:
        if words := _name_said(line):
            out.append(tuple(_cased(w) for w in words))
        elif not (out or _head_of(line) or _EMAIL.search(line) or _PHONE.search(line) or _PLACE.search(line)
                  or _NOT_A_NAME.search(line) or _ROLE.search(line)):
            break
    return out


def _name(parts: list[list[str]], email: str) -> tuple[str, str]:
    """The person's first and last name, where one of the top lines plainly is one. Two lines that read as names, or
    one of three words (is "Mary Ann Sample" Mary, or "Juan Sample Garcia" a Garcia?), leave both empty, but for an
    initial between the two; so does a job's word ("Pat Baker"), unless the person's own email says both words."""
    read = list(dict.fromkeys(w for lines in parts for w in _names(lines)))
    local = email.split("@")[0].lower()
    vouched = [w for w in read if all(len(x) > 1 and x.lower().strip(".") in local for x in (w[0], w[-1]))]
    if len(vouched) != 1:
        vouched = [w for w in read if not _ROLE.search(" ".join(w)) and not _COMPANY_WORD.search(" ".join(w))
                   and not _names_nobody(" ".join(w), True)]
    if len(vouched) != 1:
        return "", ""
    first, *between, last = vouched[0]
    plain = all(_INITIALS.fullmatch(w) for w in between) and min(len(first.strip(".")), len(last.strip("."))) > 1
    return (first, last) if plain else ("", "")


def _one(found: list[Any]) -> Any:
    """The one thing said, however often: nothing for none, or for two different ones (never a guess between them)."""
    different = list(dict.fromkeys(found))
    return different[0] if len(different) == 1 else None


TOP_MOST = 10  # the lines a person's own details stand in, at the top or under "Contact"


def _own(lines: list[str], until_work: bool) -> list[str]:
    """The lines of a part that are about the person: up to the first about somebody else, and at the top of the page
    (`until_work`) up to the first of a job or a school."""
    out: list[str] = []
    for line in lines[:TOP_MOST]:
        if _SOMEBODY.search(line) or until_work and (_span(line) or _SCHOOL_WORD.search(line)
                                                     and not (_STREET.search(line) or _OF_A_STUDENT.search(line))):
            break
        out.append(line)
    return out


# What may stand beside a phone, an email or an address and still leave it the person's own
_CONTACT_WORDS = frozenset("""phone cell cellular mobile telephone tel email e mail address location residence home
    mailing city state zip code postal name linkedin github website web portfolio personal primary secondary preferred
    main text texts call calls or best evenings mornings anytime voicemail reach at only po box unit apt apartment
    suite ste usa us united states pronouns he him his she her hers they them theirs contact me info information
    details resume curriculum vitae cv page updated permanent current fax profile link http https www com
    number numbers no ph whatsapp voice message messages landline mob cel""".split())
# ...and in a line of its own near them, saying how things stand with the person
_STATUS_WORDS = frozenset("""open available availability immediately now full part time any shift shifts day days
    night nights weekend weekends bilingual english spanish french citizen veteran army navy marine corps air force
    certified licensed relocation relocate willing work authorized to and the in for employer i am a""".split())
# ...and in a headline beside a job's own word ("Certified Nursing Assistant")
_HEADLINE_WORDS = frozenset("""professional registered experienced dedicated reliable motivated senior junior entry
    level lead head general customer guest service client retail sales warehouse production patient health home care
    food kitchen restaurant line prep night day shift team crew field machine forklift truck delivery security safety
    marketing operations auto hair graphic web substitute elementary preschool math journeyman banquet catering
    landscaping grounds plumbing roofing concrete assembly packaging hospitality culinary heavy cdl
    quality data information it help desk support systems network computer software hardware mechanical electrical
    electronics electronic industrial manufacturing maintenance equipment process test semiconductor wafer fab hvac
    solar automotive diesel welding construction medical dental nursing pharmacy veterinary administrative office
    executive accounting accounts payable receivable payroll human resources project program store floor stock
    inventory shipping receiving personal child early childhood special education teaching social licensed practical
    nurse and of ii iii iv""".split())
_HEADLINE_ENDS = re.compile(r"(?:professional|worker|student|graduate|generalist|leader|hygienist|educator|paralegal|"
                            r"stylist|cosmetologist|barber|esthetician|optician|dietitian|pharmacist|paramedic|"
                            r"firefighter|machinist|millwright|pipefitter|ironworker|mason|landscaper|translator|"
                            r"librarian|biller|coder|surveyor|drafter|estimator|warehouseman|loadmaster|sous)", re.I)
# Words of a headline with no job in it: a trade or a subject, a licence, a card or a degree, how far along someone is,
# what they look for ("CDL Class A", "Computer Science Student", "Open to remote work"). A line of these names nobody.
# The parts of an employer or an agency that are named with them are in _A_PLACE_OF_WORK
_NOBODYS_WORDS = _HEADLINE_WORDS | _STATUS_WORDS | frozenset("""science sciences art engineering technology
    technician business administration management accounting finance economics communications computers
    mathematics physics chemistry authorization authorized biology biotechnology environmental mechatronics
    industrial civil chemical aerospace aviation automation robotics materials microelectronics machining
    refrigeration carpentry healthcare medicine psychology sociology history literature journalism photography
    nutrition kinesiology criminal justice cosmetology phlebotomy billing coding logistics leadership
    maintenance major minor degree degrees diploma ged bachelor bachelors master masters associate associates
    arts college high school senior junior sophomore freshman student graduate grad recent new class endorsement
    endorsements passenger hazmat tanker doubles triples certificate certificates certification certifications
    cert card cards handler handling medication swing notary public seasonal scanner rf armed unarmed license
    licence drivers driver's guard cpr first aid bls acls osha epa aws ase nate servsafe tips universal clean
    room cleanroom experience experienced years year months yrs over more than with of on up by remote hybrid
    onsite travel local clearance secret top active visa status u s coast national honorably honorable
    discharged discharge retired disabled reserve excel word powerpoint sql python java javascript html css cad
    autocad solidworks plc microsoft office quickbooks hardworking friendly dependable punctual fast learner
    team player detail oriented results driven strong valid own transportation housekeeping languages language
    fluent native intermediate advanced basic beginner proficient mandarin tagalog vietnamese arabic portuguese
    korean russian hindi german cantonese summary objective skills title headline background trained training
    qualified dba self employed freelance only no not required needed sponsorship eligible us usa start starting
    asap soon""".split())
# ("Advanced Auto", "Universal Logistics": an employer's name may begin so, unless a job or something held follows)
_BRAND_LIKE = re.compile(r"^\W{0,3}(?:Advanced|Universal|Fast|Strong|Clean|Local|National|Top|Reserve|Valid|General|"
                         r"Special|Custom|Basic|Active|Native|Coast)\s(?!room|learner|driving)", re.I)
# ...and what a person looks for, where the line begins by saying so ("Seeking a position in retail")
_LOOKS_FOR = re.compile(r"^\W{0,3}(?:actively |currently )?(?:seeking|looking for|interested in|open to|"
                        r"available for)\b", re.I)
_LOOKED_FOR = frozenset("""seeking looking interested position positions job jobs opportunity opportunities employment
    career role roles work internship apprenticeship temporary permanent seasonal contract actively
    currently""".split())
_CREDENTIAL = re.compile(r"(?:rn|lpn|lvn|bsn|msn|adn|cna|cma|rma|ccma|rdh|rda|cpht|emt|eit|pe|pmp|cpa|mba|phd|jd|dds|"
                         r"dvm|np|pa|crna|rrt|cst|cssbb|shrm|phr|sphr|nasm|ccna|mcsa|a\+|bs|ba|ms|ma|aa|as|aas|bba|"
                         r"[a-z]?\d{1,3}[a-z]?|\d{1,2}(?:st|nd|rd|th))", re.I)
# A line of trade words that may still be an employer's part or an agency: whose phone follows isn't said
_A_PLACE_OF_WORK = re.compile(
    r"\b(?:office|offices|store|stores|shop|desk|human resources|hr|payroll|accounts|services|support|solutions|"
    r"systems|group|supply|staffing|agency|center|centre|clinic|hospital|reception|dispatch|department|dept|care|"
    r"repair|company|home health|partners|associates|division|team)$|"
    r"^\W{0,3}(?:warehouse|pharmacy|restaurant|kitchen|hotel|security|dental|medical|maintenance|shipping|receiving|"
    r"operations|management|administration|sales|accounting|finance|marketing|production|store|retail|home|work|"
    r"nursing|health|food|delivery|technology|engineering|logistics|business|school|high school|college|education|"
    r"data|information|quality|service|customer|field|"
    r"(?:current )?employer|fax|leader|lead|assistant|representative|general|personal|human|social|national|"
    r"local|new|staff)\W{0,3}$", re.I)
_OF_A_STUDENT = re.compile(r"\b(?:student|graduate|senior|junior|sophomore|freshman|major)(?!\w)", re.I)
_AT_A_SCHOOL = re.compile(r"(?<=\b(?:student))(?: at| of| from) [^|,\t]{2,60}|"
                          r"(?<=\b(?:graduate))(?: of| from) [^|,\t]{2,60}", re.I)  # ("Student at Example College")
# A line the desk doesn't know, that still names nobody: a sentence of small words, or one that says what is held
_HELD = re.compile(r"\b(?:certified|certificates?|certifications?|licen[sc]ed?|card|endorsements?|degree|diploma|"
                   r"bachelor(?:['’]?s)?|student|graduate|major|experience|veteran|clearance|bilingual)\b", re.I)
_ENDS_HELD = re.compile(r"\b(?:certificate|certification|licen[sc]e|card|endorsement|degree|diploma|student|graduate|"
                        r"certified|belt)(?: #?\d{1,12})?$", re.I)
_SOMEBODYS = re.compile(
    r"['’]s\b(?<!driver['’]s)(?<!bachelor['’]s)(?<!master['’]s)(?<!associate['’]s)|"
    r"\b(?:roommates?|sister|brother|mom|dad|mother|father|cousin|aunt|uncle|family|neighbou?r|friend|emergencia|"
    r"contacto|call|calls|ask|reach(?! truck)|reached|resume|leave|message|messages|text|phone|phones|cell|number|"
    r"contact|voice|voicemail|email|via|through|care of|case|account|job|career|"
    r"employment|placement|recruit\w{0,5}|hiring|talent|"
    r"counselor|parole|probation|union|legal|landlord|pastor|guardian|sponsor|interpreter|"
    r"is|has|will|he|she|they|who|whose)\b", re.I)
_SAID_OF_SELF = re.compile(r"(?:(?:Fully|Highly|Newly|Recently|Currently|Eager|Ready|Quick|Proud|Happy|Able)\b|"
                           r"[A-Za-z]{2,20}[-–][A-Za-z]{2,20}|[A-Z][a-z]{3,20}(?:ing|ed|ful|ous|able|ible|ate))")
_THEIR_LINE = re.compile(r"(?:current )?employer|fax|work|office|leader", re.I)  # (whose number comes next)
_THEIR_HELPER = re.compile(r"(?:assistant|representative|(?:team )?lead)", re.I)  # (their own only under their name)
_FAX = re.compile(r"\bfax\b", re.I)
_OWN_SITE = re.compile(r"(?<![\w@.])(?:[\w\-]{1,63}\.){1,4}[a-z]{2,10}(?:/[\w\-./]{0,80})?(?![\w@])", re.I)
_A_STREET_WORD = re.compile(r"^\d{1,6} (?:[NSEW]\.? |(?:north|south|east|west|camino|calle|via|el|la|las|los|"
                            r"avenida|paseo|county|state|highway|hwy|route|rural)\b|"
                            r"(?:broadway|esplanade|alameda|the strand)$)|"
                            r"\d(?:st|nd|rd|th)\b| (?:apt|unit|ste|suite|lot|spc)\b", re.I)
_SURNAMES = frozenset("baker cook butcher painter porter carpenter gardener steward church chandler".split())
_NUMBER_AND_STREET = re.compile(r"^\d{1,6} [A-Z0-9][\w.'’\- ]{2,50}$")  # (over its town's line)
_FROM_ANOTHER = re.compile(r"\b(?:submitted|presented|represented|provided|prepared|staffing|agency)\b", re.I)
_NICKNAME = re.compile(r"\s[\"“][A-Za-z.'’\-]{1,20}[\"”](?=\s)")  # (Robert "Bob" Sample)
_LAST_FIRST = re.compile(r"([A-Z][\w'’\-]{1,30}),\s{0,3}([A-Z][\w'’\-]{1,30})(?: [A-Z]\.?)?")  # ("Sample, Mary")
_STATE_LAST = re.compile(rf" ({_STATE_NAMES})(?: \d{{5}})?$", re.I)
_A_WAY = "\x01"  # (where a phone, an email or a link stood)


def _alike(one: tuple[str, ...], other: tuple[str, ...]) -> bool:
    return (one[0], one[-1]) == (other[0], other[-1])


def _vouched(name: tuple[str, ...], lines: list[str], wholly: bool = False) -> bool:
    """Whether an email in the lines is made of the name: its first and last ("lee.sample", "lsample"), or, unless
    `wholly`, either of them."""
    first, last = name[0], name[-1]
    for line in lines:
        for found in _EMAIL.finditer(line):
            local = found.group().split("@")[0].casefold()
            if len(last) > 1 and last in local and (first in local or local[0] == first[0]):
                return True
            if not wholly and any(len(x) > 2 and x in local for x in (first, last)):
                return True
    return False


def _name_here(piece: str, line: str, vouching: list[str]) -> tuple[str, ...]:
    """The name a piece of a line is, in small letters, or none: a job's or an employer's word in it ("Case Manager",
    "Example Staffing") makes it none, but for a surname ("Pat Baker") or where an email in the lines is made of it."""
    said = " ".join(_NICKNAME.sub(" ", piece).split())
    words = _name_said(said)
    plain = bool(words) and not _COMPANY_WORD.search(said) and not _ROLE.search(said)
    if not words and piece.strip(" ") == line.strip(" ") and 2 <= len(said.split()) <= 4 and _NAME.fullmatch(said):
        words = said.split()  # ("Taylor French")
    name = tuple(w.casefold() for w in words)
    return name if words and (plain or words[-1].casefold() in _SURNAMES and len(words) == 2
                              and words[0].casefold() not in _HEADLINE_WORDS or _vouched(name, vouching, True)) else ()


# An occupation at a line's end ("Dog Groomer", "Night Auditor"). Not one somebody else may be to the person ("Housing
# Specialist"), nor one that is as often a surname ("Jordan Cook"), unless the desk knows every word before it
_AN_OCCUPATION = re.compile(
    r"[a-z]{3,20}(?:ician|ologist|grapher|therapist)|technologist|therapist|auditor|preparer|groomer|adjuster|"
    r"underwriter|appraiser|florist|jeweler|locksmith|glazier|rigger|logger|grower|brewer|roaster|decorator|animator|"
    r"illustrator|copywriter|marketer|lineman|deckhand|boilermaker|toolmaker|caster|handyman|estimator|drafter|finisher|midwife|"
    r"builder|cutter|polisher|grinder|pilot", re.I)
# (of the jobs' own words, _ROLE)
_NOT_THEIRS_FOR_SURE = frozenset("""manager associate specialist assistant supervisor lead representative rep
    agent member worker officer nurse aide teacher tutor coordinator administrator director consultant secretary
    owner president chief partner fellow instructor advisor adviser teammate expert ambassador trainee counselor
    superintendent coach volunteer foreman hand recruiter buyer controller sergeant corporal attendant intern
    host""".split()) | _SURNAMES
_WITH_AN_OCCUPATION = frozenset("""medication swing graveyard overnight tax pet dog cat nail event wedding
    floral respiratory speech physical occupational massage yoga fitness radiologic ultrasound surgical mri ct
    lab laboratory optical bus shuttle taxi transit school pastry sushi grill fry short order mail postal route
    cable telecom fiber tower wind cnc mig tig structural sheet metal tile carpet cabinet glass window pool pest
    control lawn tree irrigation small engine marine motorcycle tire parts collision body video audio sound
    lighting stage photo content copy technical ui ux product brand digital seo media loss prevention claims
    audit compliance credit armed unarmed seasonal commercial residential notary public behavioral behavior
    autism sterile water wastewater tractor trailer box van pallet jack reach""".split())


def _an_occupation(said: str, any_words: bool) -> bool:
    """Whether a piece of a line is an occupation with what kind before it, in words the desk knows or, with
    `any_words`, in any (five at most, an occupation last)."""
    words = [w.casefold() for w in _WORDS.findall(said)]
    if not 1 <= len(words) <= 5 or not (_AN_OCCUPATION.fullmatch(words[-1]) or _ROLE.fullmatch(words[-1])
                                        and words[-1] not in _NOT_THEIRS_FOR_SURE):
        return False
    return any_words and not _SOMEBODYS.search(said) or all(
        w in _NOBODYS_WORDS or w in _WITH_AN_OCCUPATION or _AN_OCCUPATION.fullmatch(w) or _ROLE.fullmatch(w)
        or len(w) == 1 for w in words)


def _names_nobody(said: str, beside_name: bool = False) -> bool:
    """Whether a piece of a line is a headline made of a trade's, a licence's, a degree's or a subject's words, which
    names nobody ("CDL Class A", "Forklift Certified", "Open to remote work"). Not one that may be an employer's part
    ("Human Resources", "Office"), nor a job somebody else may do for them ("Manager"), unless the name is beside it."""
    words = [w.casefold().replace("’", "'") for w in _WORDS.findall(said)]
    looks = bool(_LOOKS_FOR.match(said))
    if not words or _A_PLACE_OF_WORK.search(said.strip(" .")) or _FROM_ANOTHER.search(said) \
            or _THEIR_ROLE.search(said) and not (looks or beside_name) \
            or _BRAND_LIKE.match(said) and not (_HELD.search(said) or _ROLE.search(said)):
        return False
    if _an_occupation(said, beside_name):  # (right under the name, or beside it, "Drywall Installer" is the person)
        return True
    return all(w in _NOBODYS_WORDS or looks and w in _LOOKED_FOR or len(w) == 1 or w.isdigit() and len(w) < 5
               or _CREDENTIAL.fullmatch(w) or _ROLE.fullmatch(w) or _HEADLINE_ENDS.fullmatch(w) for w in words)


def _passes_for_nobody(line: str) -> bool:
    """Whether a line the desk doesn't know still can't be another person's or an employer's: every piece of it is a
    headline it knows or an occupation ("Reptile Groomer"), ends in what is held ("Alcohol Awareness Card"), or is
    said in small words ("Results-driven leader"). A capital word it doesn't know ("Jordan", "Quartzline") may be a
    name, and is one here."""
    if _SOMEBODY.search(line) or _SOMEBODYS.search(line) or _THEIR_ROLE.search(line) or _FROM_ANOTHER.search(line) \
            or _A_PLACE_OF_WORK.search(line.strip(" .")) or _bare(line) != line:
        return False
    for piece in [p.strip() for x in _APART.split(line) for p in x.split(",") if p.strip()]:
        if _names_nobody(piece) or _ENDS_HELD.search(piece) or _an_occupation(piece, True):
            continue
        words = _WORDS.findall(piece)
        unknown = [w for w in words if w.casefold() not in _NOBODYS_WORDS | _WITH_AN_OCCUPATION
                   and not _CREDENTIAL.fullmatch(w) and not _ROLE.fullmatch(w)]
        if _BRAND_LIKE.match(piece) and not _ROLE.search(piece):
            return False
        if not unknown:
            continue
        of_self = bool(_SAID_OF_SELF.match(piece))
        if len(words) < 3 and not (of_self and words[-1].islower()) \
                or any(w[0].isupper() for w in unknown if w != words[0]) \
                or words[0] in unknown and words[0][0].isupper() and not of_self:
            return False
    return True


def _without_places(line: str) -> str:
    """A line without its streets and its towns the desk knows (or with a ZIP code or a street beside them)."""
    text = _STREET.sub("\t", line)
    out, after = "", 0
    for found in _PLACE.finditer(text):
        city, state = (found[1], found[2]) if found[1] else (found[4], found[5])
        at = _town_of(city, state)
        if at is None and (text != line or found[3] or found[6]) and not _COMPANY_WORD.search(city):
            at = 0
        if at is not None:
            out += f"{text[after:found.start() + at]}\t"
            after = found.end()
    return out + text[after:]


def _theirs_alone(line: str, name: tuple[str, ...], under_name: bool, before_place: bool,
                  vouching: list[str]) -> tuple[bool, tuple[str, ...]]:
    """Whether everything a line says is known to be the applicant's own: their name, address, phone, email and links
    with a label for them, how things stand with them, or a headline of a job's words. And the name on it, if any. A
    word the desk doesn't know, or another person's name, and it isn't."""
    marked = _PHONE.sub(_A_WAY, _LINK.sub(_A_WAY, _EMAIL.sub(_A_WAY, line)))
    if surname := name[-1] if name else (_name_said(line) or [""])[-1].casefold():  # ("taylorsample.example.com")
        marked = _OWN_SITE.sub(lambda m: _A_WAY if surname in m.group().casefold() else m.group(), marked)
    marked = _AT_A_SCHOOL.sub(
        lambda m: "" if _SCHOOL_WORD.search(m.group()) and _A_WAY not in m.group() else m.group(), marked)
    rest = _SINGLE.sub(" ", _without_places(_NAME_LABEL.sub("", marked)))
    begins = _APART.split(rest.strip())[0].strip(" .:")
    if _THEIR_LINE.fullmatch(begins) or not under_name and _THEIR_HELPER.fullmatch(begins):
        return False, ()
    if before_place and _NUMBER_AND_STREET.match(rest) and _A_STREET_WORD.search(rest) \
            and not _COMPANY_WORD.search(rest) and not _ROLE.search(rest):
        return True, ()
    on_it: tuple[str, ...] = ()
    if not name and (turned := _LAST_FIRST.fullmatch(rest.strip())):
        on_it = (turned[2].casefold(), turned[1].casefold())
        if _vouched(on_it, vouching, True):
            return True, on_it
        on_it = ()
    whole = rest
    for piece in [p for x in _APART.split(rest) for p in x.split(",")]:
        label, colon, after = piece.partition(":")
        way = _A_WAY in piece
        named = all(w.casefold() in _CONTACT_WORDS or w in "CPMHTEcpmhte" for w in _WORDS.findall(label))
        if colon and not named and (way or not after.strip() or not _names_nobody(label)):  # ("Clearance: Secret")
            return False, ()
        piece = piece.replace(_A_WAY, " ").replace(":", " ")
        # (a label's words, "Telephone Number", and a headline's, "Hair Stylist", make no name)
        if (name or on_it) and all(w.casefold() in _CONTACT_WORDS for w in _WORDS.findall(piece)):
            continue
        headline = bool(name or on_it) and not way and (
            _A_WAY not in marked or bool(on_it) or _vouched(name, [line], True)) \
            and _names_nobody(piece, under_name or bool(on_it))
        if headline and not _alike(tuple(piece.casefold().split() or ("",)), name or on_it):
            continue
        if found := _name_here(_NAME_LABEL.sub("", piece.strip()), whole, vouching):
            if name and not _alike(found, name) or on_it and not _alike(found, on_it):
                return False, found
            on_it = found
            continue
        words = [w.casefold() for w in _WORDS.findall(piece)]
        known = {*(name or on_it), *_CONTACT_WORDS}
        if all(w in known or len(w) == 1 or w.isdigit() and len(w) < 6 for w in words):
            continue
        said = piece.strip()
        if _a_town(said) or _STATE_ALONE.fullmatch(said) or (state := _STATE_LAST.search(said)) \
                and _known_town(said[:state.start()], _STATE_CODES[state[1].casefold()]):
            continue  # ("Mesa Arizona 85201")
        if way:  # (a phone's own piece says nothing else: "Assistant 602-555-0100" is somebody's)
            return False, ()
        if on_it and all(_AFTER_NAME.fullmatch(f", {w}") or len(w) < 6 and w.isupper() for w in _WORDS.findall(piece)):
            continue
        if all(w in _STATUS_WORDS or w in _CONTACT_WORDS or len(w) == 1 for w in words):
            continue
        a_job = any(_ROLE.fullmatch(w) for w in words) or bool(_HEADLINE_ENDS.fullmatch(words[-1]))
        if a_job and all(_ROLE.fullmatch(w) or w in _HEADLINE_WORDS or w in _STATUS_WORDS
                         or _HEADLINE_ENDS.fullmatch(w) for w in words) \
                and (under_name or on_it or not _THEIR_ROLE.search(piece)):  # ("Store Manager" right under it)
            continue
        return False, ()
    return True, on_it


def _reach(lines: list[str], name: tuple[str, ...]) -> tuple[list[str], tuple[str, ...]]:
    """The lines a part begins with that are all known to be the applicant's own (whose name is `name`, where it is
    already read), and their name. The first line that isn't ends them: a phone after it may be anyone's. But where it
    can't be anyone else's line, and the contact lines under it hold an email made of the person's whole name, or that
    name again, that whole run is theirs."""
    out: list[str] = []
    run: list[str] | None = None  # (the lines after one the desk doesn't know, until one of them says whose they are)
    under = False
    for n, line in enumerate(lines[:TOP_MOST]):
        if _SOMEBODY.search(line) or _span(line) or _SCHOOL_WORD.search(line) and not (
                _STREET.search(line) or _OF_A_STUDENT.search(line) or name and _names_nobody(line)):
            break
        next_is_place = n + 1 < len(lines) and bool(_PLACE.search(lines[n + 1]))
        theirs, found = _theirs_alone(line, name, under, next_is_place, lines[:TOP_MOST])
        if not theirs and name and out and _passes_for_nobody(line):
            run, under = [], False
            continue
        if not theirs:
            # (another name, or no name yet above a line the desk doesn't know: nothing says whose the lines are)
            if out and (not name or found and not _vouched(name, out)):
                return [], name
            break
        name = name or found
        under = bool(found)
        if run is None:
            out.append(line)
            continue
        run.append(line)
        if found or _vouched(name, [line], True):
            out += run
            run = None
    return out, name


def _bare(line: str) -> str:
    """A line without its phone numbers, emails and links."""
    return _PHONE.sub("\t", _LINK.sub("\t", _EMAIL.sub("\t", line)))


def _address(lines: list[str], name: tuple[str, str]) -> dict[str, str]:
    """The person's street, town, state and ZIP code, from lines that are an address and nothing more, beside a phone,
    an email, or the name at most. A town in a sentence ("5 years at a grill in Las Vegas, NV", "relocating to Denver,
    CO") isn't theirs. Of two addresses, none."""
    towns: list[tuple[str, str]] = []
    zips: list[str] = []
    streets: list[str] = []
    for line in lines:
        if _ELSEWHERE.search(line):
            continue
        for part in _APART.split(_bare(line)):
            street = _STREET.search(part)
            rest = f"{part[:street.start()]} {part[street.end():]}" if street else part
            place = _PLACE.search(rest)
            if place:
                city, state = (place[1], place[2]) if place[1] else (place[4], place[5])
                before, after = rest[:place.start()], rest[place.end():]
                at = _town_of(city, state)
                if at is None and (street or place[3] or place[6]):  # (a small town, by its ZIP code or its street)
                    at = 0
                if at is None:
                    continue
                rest = f"{before} {city[:at]} {after}"
            said = [w.casefold() for w in _WORDS.findall(_ADDRESS_LABEL.sub(" ", rest))]
            if said and (len(said) < 2 or (said[0], said[-1]) != (name[0].casefold(), name[1].casefold())):
                continue
            if street and not _KIND_OF_JOB.search(street.group()):  # ("10 Years on the Way")
                streets.append(street.group(1).strip(" ,"))
            if place:
                read = places.read_place(f"{city[at:]}, {state}")
                if read["ok"]:
                    towns.append((read["city"], read["state"]))
                    zips += [z for z in (place[3], place[6]) if z]
    town, street_said = _one(towns), _one(streets)
    if len(set(towns)) > 1 or len(set(streets)) > 1:
        return {}
    out = {"line1": street_said or ""}
    if town:
        out.update(city=town[0], state=town[1], postal_code=_one(zips) or "")
    return out


def _person(heads: list[str], top: list[str], contacts: list[tuple[bool, list[str]]]) -> dict[str, str]:
    """The person's own name and details: from the top of the page, Word's page header, and what stands under a heading
    for contact details, and from nowhere else in the resume. A phone, an email or an address counts only where every
    line from the start of its part down to it is known to be theirs (_reach): a line above it that says something
    else may say whose it is. The page header counts only with their name or an email made of it in it (an agency's
    own header is its own), and so does a "Contact" after another part has begun (an employer's)."""
    out = dict.fromkeys(("first_name", "last_name", "email", "phone", "line1", "city", "state", "postal_code"), "")
    # (where a line says who the candidate is, the person's own details begin there, whatever an agency put above it)
    labelled = next((i for i, x in enumerate(top[:TOP_MOST])
                     if _APPLICANT.match(x) and _NAME_LABEL.match(x) and _name_said(x)), None)
    whole, top = top, top[labelled or 0:]
    theirs, name = _reach(top, ())
    above, named_above = _reach(heads, name)
    if above and (named_above and not name or name and (any(_vouched(name, [x]) for x in above) or any(
            _alike(found, name) for x in above if (found := _theirs_alone(x, name, False, False, above)[1])))):
        theirs = [*above, *theirs]
        name = name or named_above
    # (a top with an agency's line in it, "Example Staffing", "Presented by": a "Contact" there may be the agency's)
    agency = any(x not in theirs and (_FROM_ANOTHER.search(x) or len(x.split()) < 7 and _COMPANY_WORD.search(x)
                                      and not _ROLE.search(x)) for x in [*heads[:3], *whole[:3]])
    if not name and len(read := set(_names(top[:3]))) == 1:  # (under a line that ended what is known to be theirs)
        name = tuple(w.casefold() for w in read.pop())
    for late, part in contacts:
        own, found = _reach(part, name)
        if len(own) < min(len(part), TOP_MOST) and any(
                (n := _name_said(x.split(",")[0])) and name and not _alike(tuple(w.casefold() for w in n), name)
                for x in part[:TOP_MOST]):
            continue  # (somebody else's name stands in it)
        if not late and not agency and labelled is None or name and any(
                _vouched(name, [x]) or name[0] in x.casefold() and name[-1] in x.casefold() for x in own):
            theirs += own
            name = name or found
    # (a line that names what somebody does, "Shift manager 602-555-0110", or a fax number: no phone or email of it)
    def beside(line: str) -> bool:  # ("Lee Sample | Store Manager | 602-555-0101")
        return bool(name) and not _FAX.search(line) and any(
            _alike(tuple(w.casefold() for w in said), name) for p in _APART.split(line) if (said := _name_said(p)))

    reach = [x for x in theirs if not _THEIR_ROLE.search(x) or beside(x)]
    emails = [m.group() for x in reach for m in _EMAIL.finditer(x)]
    if _one([x.lower() for x in emails]):
        out["email"] = emails[0]
    out["phone"] = _one(["-".join(m.groups()) for x in reach
                         for m in _PHONE.finditer(_LINK.sub("\t", _EMAIL.sub("\t", x)))]) or ""
    parts = [_own(heads[:2], True), _own(top[:3], True), *(_own(p[:2], False) for late, p in contacts if not late)]
    if labelled is not None:
        parts = [top[:1]]
    out["first_name"], out["last_name"] = _name(parts, out["email"])
    out.update(_address(theirs, (out["first_name"], out["last_name"])))
    return out


# ------------------------------------------------------------------ jobs
# a line that says what was done ("Ran the register"), never a job's title or employer
_DUTY = re.compile(r"^(?:(?!(?:Certified|Licensed|Registered|United|Allied|Advanced|Integrated|Limited)\b)"
                   r"[A-Z][a-z]{1,20}ed|Ran|Led|Built|Made|Kept|Took|Wrote|Sold|Set|Cut|Held|Drove|Fed|Met|Won|"
                   r"Gave|Taught|Responsible|Duties|Worked|Reason)\b")
_COMPANY_WORD = re.compile(
    r"\b(inc|llc|corp|corporation|company|co|group|store|stores|market|markets|restaurant|cafe|hospital|services|"
    r"systems|solutions|industries|logistics|foods|hotel|resort|center|bank|staffing|plant|depot|school|schools|"
    r"university|district|city of|shop|grill|diner|farms?|medical|clinic|manufacturing|electronics|semiconductor|"
    r"technologies|bakery|pizza|burger|coffee|church|library|county of|county|airlines|supply|motors|college|"
    r"warehouse club|fitness|roadhouse|partners|enterprises|associates|international|labs?|laboratories)\b", re.I)
_LEGAL = re.compile(r"\s{0,3}(?:inc|llc|co|corp|ltd|lp)\b", re.I)
_LEGAL_END = re.compile(r"\b(?:inc|co|llc|corp|ltd)\.$", re.I)
_LONG_WORD = re.compile(r"[^\W\d_]{4,}")
_WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
# Kinds of work, shifts and departments: a part made of these alone is where in a place, never whose place it is
_DEPARTMENT = frozenset("""maintenance equipment team teams department dept operations night day days morning evening
    overnight shift shifts first second third 1st 2nd 3rd sales support service services front back end of house
    production quality control assurance kitchen warehouse grocery produce deli bakery pharmacy electronics housekeeping
    security receiving shipping customer guest inventory facilities line floor crew fresh frozen dairy meat seafood
    apparel cash wash packaging assembly test testing manufacturing engineering and the a in level i ii iii iv unit area
    region regional group lead training safety cleaning stocking handling general admin administration office it hr
    human resources finance accounting marketing process fab clean room cleanroom etch lithography metrology swing
    weekend weekends unloading loading freight opening closing""".split())
_KIND_OF_JOB = re.compile(
    r"^(?:(?:full|part)[\s\-]?time|seasonal|temp(?:orary)?|contract(?:or)?|permanent|remote|hybrid|on[\s\-]?site|"
    r"freelance|internship|casual|per diem|prn|w-?2|1099)(?:\s(?:job|position|role|work))?$|"
    r"\b(?:hours|hrs)\b|/\s?h(?:ou)?r\b|\bper (?:week|hour|day)\b|"
    r"^\(?(?:\d{1,2}|one|two|three|four|five|six)\+?\s(?:years?|yrs?|months?|mos?)\b", re.I)
_KIND_BESIDE = re.compile(r"\s{0,3}\((?:(?:full|part)[\s\-]?time|seasonal|temp(?:orary)?|contract|remote|internship|"
                          r"hybrid)\)", re.I)
# What a line may date that isn't a job, unless its last word is a job's ("Project Manager")
_NOT_A_JOB = re.compile(r"\b(?:award\w{0,3}|of the (?:year|month|quarter|week)|training|certifi\w{0,7}|course|program|"
                        r"project|promotion|hono[u]?rs?|scholar\w{0,5}|recognition|achievement|goal|budget)\b"
                        r"(?<!in training)", re.I)
_AN_AWARD = re.compile(r"\b(?:awards?|awarded|(?:employee|associate|volunteer|member|server|driver) of the)\b", re.I)
_LINE_LABEL = re.compile(r"^[A-Za-z][A-Za-z /]{1,30}:")
# ("Cash Handling", "Stocking Shelves": two or three words, one of them something done)
_A_DUTY = re.compile(r"(?:[a-z]{3,20}ing(?: [a-z]{1,20}){1,2}|(?:[a-z]{1,20} ){1,2}[a-z]{3,20}ing)", re.I)


def _heading_like(line: str) -> bool:
    """Whether a line reads as a title, an employer or a place, and not as something said about the work."""
    if _BULLET.match(line) or len(line) > 100 or _DUTY.match(line) and not _unplace(line)[1] \
            or _LINE_LABEL.match(line):
        return False
    if line.rstrip().endswith((".", "!", "?", "…")) and not _LEGAL_END.search(line):
        return False
    words = _LONG_WORD.findall(line)
    return len(line.split()) <= 12 and (not words or sum(w[0].isupper() for w in words) * 2 > len(words))


def _departmental(part: str) -> bool:
    words = [w.lower() for w in _WORDS.findall(part)]
    return all(w in _DEPARTMENT or w.isdigit() for w in words)


_LABEL_ALONE = re.compile(r"(?:employer|company|position|job title|title|dates?|from|to|location|place)", re.I)


def _comma_split(part: str) -> list[str]:
    """A part's pieces at its commas, "Example Services, Inc." kept as one, and a state with the unknown town before it
    left out ("Example Supply, Zzville, AZ")."""
    out: list[str] = []
    for piece in part.split(","):
        said = piece.strip()
        if not said:
            continue
        if out and _LEGAL.match(said):
            out[-1] = f"{out[-1]}, {said}"
        elif out and _STATE_ALONE.fullmatch(said):
            if not _ROLE.search(out[-1]):
                out.pop()
        else:
            out.append(said)
    return out


def _last_piece(parts: list[str]) -> str:
    return pieces[-1] if parts and (pieces := _comma_split(parts[-1])) else ""


def _title_company(parts: list[str], placed: str = "", unsure: str = "") -> tuple[str, str]:
    """Which part is the title and which the employer. The title has a word a job's title has, the employer hasn't; a
    department after a title's comma ("Technician, Equipment Maintenance") is the title's. Where two could be either,
    that one stays empty; and an employer with no title beside it needs a word an employer's name has, or its town
    beside it (`placed`). `unsure` may be a duty written like a heading ("Cash Handling"): never the employer."""
    titles: list[str] = []
    others: list[str] = []
    for part in parts:
        part = _KIND_BESIDE.sub("", part).strip()
        # (a town with its state unsaid is where, never whose)
        pieces = [p for p in _comma_split(part) if not _KIND_OF_JOB.search(p) and not _a_town(p)
                  and not _LABEL_ALONE.fullmatch(p)]
        joined: list[str] = []
        for piece in pieces:
            if joined and _ROLE.search(joined[-1]) and _departmental(piece):
                joined[-1] = f"{joined[-1]}, {piece}"
            else:
                joined.append(piece)
        for piece in joined:
            (titles if _ROLE.search(piece) else others).append(piece)
    if len(titles) > 1:  # ("Driver" at "Driver Services Co": the one that reads as an employer is one)
        plain = [p for p in titles if not _COMPANY_WORD.search(p)]
        if len(plain) != 1:
            return "", ""
        others += [p for p in titles if p not in plain]
        titles = plain
    named = [p for p in others if _COMPANY_WORD.search(p) and not _departmental(p) or p == placed]
    if titles and len(others) == 1:
        lone = others[0]
        return titles[0], lone if lone in named or not _departmental(lone) and lone != unsure else ""
    return titles[0] if titles else "", named[0] if len(named) == 1 else ""


def _anchor(line: str) -> tuple[str, str, str] | None:
    """A line that dates a job: its start, its end and what else it says. A sentence about the work that names years
    isn't one."""
    if _BULLET.match(line) or len(line) > 160:
        return None
    if span := _span(line):
        rest = f"{line[:span[2]]}\t{line[span[3]:]}".strip()
        if not all(_heading_like(p) or _KIND_OF_JOB.search(_unwrapped(p)) for p in rest.split("\t") if p.strip()):
            return None
        return span[0], span[1], rest
    if (found := _OPEN.search(line)) and (not line[:found.start()].strip() or _heading_like(line[:found.start()])):
        return _date(found[1]), "", line[:found.start()].strip()
    # (one date beside a job: which end of it isn't said, so neither is)
    if (lone := _LONE_FIRST.match(line)) and _heading_like(line[lone.end():]):
        return "", "", line[lone.end():]
    if (lone := _LONE_LAST.search(line)) and _heading_like(line[:lone.start()]) \
            and all(_title_company(_parts(_unplace(line[:lone.start()])[0]))):
        return "", "", line[:lone.start()]
    return None


_LABELS = r"(employer|company|position|job title|title|dates?(?: employed)?|duties|responsibilities|location)"
_LABEL = re.compile(rf"^{_LABELS}\s{{0,3}}:\s{{0,3}}(.*)$", re.I)
# (a form's cells, "Job title" beside its answer: read so only where the lines have both of a job's own labels)
_CELL_LABEL = re.compile(rf"^{_LABELS}(?:\s{{0,3}}:|\t|\s)\s{{0,3}}(.*)$", re.I)
_TITLE_LABEL = re.compile(r"^(?:job title|position)\b", re.I)
_EMPLOYER_LABEL = re.compile(r"^(?:employer|company)\b", re.I)


def _labelled(lines: list[str], label_of: re.Pattern[str]) -> list[dict[str, str]]:
    """Jobs written as labelled lines ("Employer: ...", "Position: ...", "Dates: ..."): each label says what its
    line is, and one said again begins the next job."""
    jobs: list[dict[str, str]] = []
    job: dict[str, str] = {}
    seen: set[str] = set()
    for line in lines:
        found = label_of.match(line)
        if not found:
            continue
        label, value = found[1].lower(), found[2].strip()
        key = "company" if label in ("employer", "company") else "title" if "title" in label or label == "position" \
            else "dates" if label.startswith("date") else label
        if key in ("duties", "responsibilities"):
            continue
        if key in seen:
            jobs.append(job)
            job, seen = {}, set()
        seen.add(key)
        if key == "dates":
            if span := _span(value):
                job["start"], job["end"] = span[:2]
        elif key == "company":
            job[key], town = _unplace(value)
            job.setdefault("location", town)
        else:
            job[key] = value
    jobs.append(job)
    return [j for j in jobs if j.get("title") or j.get("company")]


HEADER_MOST = 3  # the lines above a job's dates that may name it


# Words a table's heading row is made of, whatever it lists: jobs, schools or references
_COLUMN_WORDS = frozenset("""when where date dates from to start started end ended year years month months period time
    duration position positions title titles role roles job employer employers company companies organization
    organisation location city state address duties responsibilities description tasks reason hours week pay salary wage
    phone telephone email contact name school schools institution college university degree degrees major field gpa
    employed relationship occupation""".split())
# ...and those that say something by themselves ("Manager", "Diploma", "Attended"), labels only beside two of the others
_COLUMN_WORDS_BESIDE = frozenset("""manager supervisor business department diploma certificate qualification program
    study attended completed graduated graduation leaving did you graduate received earned last""".split())
# (never "yes" or "no": "Degree completed: No" is an answer, and may be all that says it wasn't finished)
_TITLE_COLUMN = re.compile(r"\b(?:position|title|role|job|occupation)s?\b", re.I)
_EMPLOYER_COLUMN = re.compile(r"\b(?:employer|company|organi[sz]ation|business)\b", re.I)
_COLUMN_JOINS = frozenset("and of for per the or".split())


def _columns(line: str) -> bool:
    """Whether a line is a table's heading row, or a cell of one: column labels and nothing else ("When Position
    Employer")."""
    words = [w.casefold() for w in _WORDS.findall(line)]
    labels = sum(w in _COLUMN_WORDS for w in words)
    return len(line) <= 120 and labels > 0 and all(
        w in _COLUMN_WORDS or w in _COLUMN_JOINS or labels > 1 and w in _COLUMN_WORDS_BESIDE for w in words)


_CELLS = re.compile(r"\s{0,3}\|\s{0,3}|\t{1,9}")
_JOB_COLUMN = re.compile(r"\b(?:position|job title|title|role|employer|company)\b", re.I)
_BEGINS_COLUMN = re.compile(r"\W{0,3}(?:date )?(?:from|start(?:ed)?)(?: date)?\W{0,3}", re.I)
_ENDS_COLUMN = re.compile(r"\W{0,3}(?:date )?(?:to|end(?:ed)?)(?: date)?\W{0,3}", re.I)
_SCHOOL_COLUMN = re.compile(r"\b(?:school|institution|college|university|degrees?|diploma|certificate|major|field|"
                            r"program|study|qualification)\b", re.I)
_GRADUATED_COLUMN = re.compile(r"\bgraduated?\b", re.I)
_ASKED_COLUMN = re.compile(r"\b(?:reason|leaving|supervisor|manager|phone|telephone|salary|wage|pay|hours|duties|"
                           r"responsibilities|description|tasks)\b", re.I)
_YES = re.compile(r"\W{0,3}(?:yes|y)\W{0,3}", re.I)


def _under_columns(lines: list[str], wanted: re.Pattern[str]) -> list[str]:
    """The lines without their heading rows, and each row under one, where it has a cell for each label, without the
    cells about something else (the reason for leaving, a supervisor): their words are no title or employer. A
    school's row keeps every cell but a plain Yes to having graduated: "Did not finish" may stand under any label."""
    out: list[str] = []
    labels: list[str] = []
    run = [_columns(x) for x in lines]
    last = ""
    for i, line in enumerate(lines):  # (a form's heading row, a cell a line: "School Name", "Did you graduate?")
        near = [x for x in lines[max(0, i - 2):i + 3] if _columns(f"Name Name {x}")]
        beside = any(run[max(0, i - 2):i]) and any(run[i + 1:i + 3]) or sum(run[max(0, i - 2):i]) > 1
        cells = [c for c in _CELLS.split(line) if c.strip()]
        if run[i] or beside and len(near) > 2 and _columns(f"Name Name {line}"):
            labels = cells if len(cells) > 1 else []
            continue
        if labels and len(cells) == len(labels):
            kept: list[str] = []
            for label, cell in zip(labels, cells, strict=True):
                if _ENDS_COLUMN.fullmatch(label) and kept and _BEGINS_COLUMN.fullmatch(last):
                    kept[-1] = f"{kept[-1]} - {cell}"
                elif _GRADUATED_COLUMN.search(label) and _YES.fullmatch(cell):
                    pass
                elif wanted is _SCHOOL_COLUMN or wanted.search(label) or not _ASKED_COLUMN.search(label):
                    kept.append(cell)
                last = label
            line = "\t".join(kept)
        out.append(line)
    return out


def _jobs(lines: list[str]) -> list[dict[str, str]]:
    # (a heading row on one line, its columns run together, "Position Employer": so are the rows under it, and which of
    # a row's words are the title and which the employer isn't said)
    run_together = any(_columns(x) and len(_parts(x)) == 1 and _TITLE_COLUMN.search(x) and _EMPLOYER_COLUMN.search(x)
                       for x in lines)
    lines = _under_columns(lines, _JOB_COLUMN)
    if any((m := _LABEL.match(x)) and m[1].lower() in ("employer", "position", "job title") for x in lines):
        return _labelled(lines, _LABEL)
    if any(map(_TITLE_LABEL.match, lines)) and any(map(_EMPLOYER_LABEL.match, lines)):
        return _labelled(lines, _CELL_LABEL)
    anchors = {i: a for i, x in enumerate(lines) if (a := _anchor(x))}
    order = sorted(anchors)
    if not order:
        return []
    # (how many lines the resume writes above a job's dates: those above the first, where nothing else stands yet)
    header = 0
    while header < min(order[0], HEADER_MOST) and _heading_like(lines[order[0] - 1 - header]):
        header += 1
    jobs: list[dict[str, str]] = []
    used: set[int] = set(order)
    inherited = 0
    plain_over = True
    over = ""  # the employer whose line stood above this one's title: a title alone under it is there too
    for n, i in enumerate(order):
        start, end, rest = anchors[i]
        own_line, town = _unplace(_STREET.sub("\t", rest))
        parts = _parts(own_line)
        placed = _last_piece(parts) if town else ""
        title, company = own_title, own_company = _title_company(parts, placed)
        inline = bool(title and company)
        if run_together:
            jobs.append({"title": "", "company": "", "location": town, "start": start, "end": end})
            continue

        def heading(j: int) -> bool:
            return 0 <= j < len(lines) and j not in used and _heading_like(lines[j]) and not _AN_AWARD.search(lines[j])

        def take(j: int) -> list[str]:
            nonlocal town, placed
            used.add(j)
            text, place = _unplace(_STREET.sub("\t", lines[j]))
            found = _parts(text)
            if place and not town:
                town, placed = place, _last_piece(found) or placed
            return found

        above: list[str] = []
        unsure = ""
        if not inline and header:
            j = i - 1
            while len(above) < HEADER_MOST and i - j <= header and heading(j):
                # (under the first job there may be duties written with no mark, down to the line above this one)
                unsure = lines[j] if n and _A_DUTY.fullmatch(lines[j]) else unsure
                above = [*take(j), *above]
                j -= 1
            title, company = _title_company([*above, *parts], placed, unsure)
            if above and not company:  # (its employer on the line under the dates)
                nearer = i + 1 < len(lines) and any(k in anchors for k in range(i + 1, i + 1 + header + 1))
                if title and not nearer and heading(i + 1) and (more := take(i + 1)):
                    if not all(_title_company([title, *more], placed)):
                        more = []
                    title, company = _title_company([*above, *parts, *more], placed)
        elif not inline:
            below: list[str] = []
            j = i + 1
            while len(below) < HEADER_MOST and heading(j) and not (title and company):
                unsure = lines[j] if _A_DUTY.fullmatch(lines[j]) else unsure
                below += take(j)
                title, company = _title_company([*parts, *below], placed, unsure)
                j += 1
            above = below
        if title and not company and not above and over:
            company = over
            inherited += 1
            if jobs and jobs[-1]["company"] == company and not jobs[-1]["title"]:
                jobs.pop()  # (the employer's own line, with the years there as a whole: each title has its own)
        elif company and (own_company and not title or own_title and not own_company):
            over = company  # (on a line of its own, for the titles under it)
            plain_over = plain_over and bool(town or own_company or _COMPANY_WORD.search(company))
        else:
            over = ""
        # (dates beside words that name neither a job nor an employer: an award, a shift, a project)
        if not title and not company and len(parts) == 1 and "," not in parts[0]:
            continue
        if parts and not above:
            said = _WORDS.findall(title)
            if _NOT_A_JOB.search(own_line) and not (said and _ROLE.fullmatch(said[-1])):
                continue
        if title or company or start:  # (a job whose words can't be told apart still shows, with its dates)
            jobs.append({"title": title, "company": company, "location": town, "start": start, "end": end})
    # (one text over every job, on no job's own line and with no town, date or employer's word to say it is one)
    if inherited and not plain_over and inherited >= len(jobs) - 1 and len({j["company"] for j in jobs}) == 1:
        jobs = [{**j, "company": ""} for j in jobs]
    return jobs


# ------------------------------------------------------------------ schools
_SHORT_SCHOOL = re.compile(r"(?:^|\s)(?:CC|HS|U|Tech)$|^(?:ASU|GCU|NAU|UNLV|UNR|UofA|U of A|MIT|CSN|UTI)$|"
                           r"^U(?:niv\.)? of \w")
# ("Arizona State", "Penn State": a university by its short name, where it is the whole of a part)
_STATE_SCHOOL = re.compile(rf"(?:{_STATE_NAMES}|Penn|Cal|Boise|San Jos[eé]|San Diego|San Francisco|Fresno|"
                           r"Wichita|Kent|Weber|Ball) State")
# A university of many campuses, each a school of its own: the town after it is in its name
_CAMPUSES = re.compile(r"\b(?:University of (Alabama|California|Colorado|Illinois|Maryland|Massachusetts|Michigan|"
                       r"Minnesota|Missouri|Nebraska|Nevada|North Carolina|Tennessee|Texas|Wisconsin)|"
                       r"California State (?:Polytechnic )?University)(?:,\s{0,2}|\s{0,2}[\-–—]\s{0,2}| at )"
                       r"([A-Z][a-z]{1,20}(?: [A-Z][a-z]{1,20}){0,2})\b")
# What stands beside a school's name and says where in it: a campus, a school inside a university, its state
_A_CAMPUS = re.compile(r"(?:[A-Z][\w.'’]{1,20} ){1,3}[Cc]ampus")
# (a state's letters that are a degree's too, MA and MS, are the degree's)
_ITS_STATE = re.compile(rf"(?!M[ADS]\b)(?:{_US})\.?")
_SCHOOL_KIND = re.compile(r"\b(?:high |secondary )?school (?:diploma|equivalency|graduate)\b", re.I)
_JUST_A_KIND = re.compile(r"(?:the )?(?:high school|college|university|school|state university|community college|"
                          r"trade school|institute|academy)", re.I)
_A_PART_OF_ONE = re.compile(r"\b(?:schools?|college) of\b", re.I)
_SCHOOL_APART = re.compile(r"\t|\s{0,3}[|•·;]\s{0,3}|\s{1,3}[–—\-]\s{1,3}|\s{0,3}[–—]\s{0,3}|,|\s{3,9}|\(|\)|:|"
                           r"\s{1,3}(?:at|from)\s{1,3}")
_BEFORE_SCHOOL = re.compile(r"^(?:graduated|attended|graduate)(?: from)?\s{1,3}|"
                            r"\s{1,3}(?:graduated|expected|graduate|class of)\b.{0,99}$", re.I)
_NOT_A_SCHOOL = re.compile(r"\b(?:some|attended|attending|transfer\w{0,4}|classes|courses?|credits?|no|not|did|"
                           r"expected|left|withdrew|dropped|student|candidate|currently|enrolled|years?|"
                           r"toward)\b", re.I)
_UNIVERSITY = re.compile(r"\buniversity\b| State$|\bU$|^(?:ASU|GCU|NAU|UNLV|UNR|UofA|U of A|MIT)$|"
                         r"^U(?:niv\.)? of ", re.I)
_UNIVERSITY_DEGREE = re.compile(r"(?i:bachelor|master|doctor|ph\.?d)|B\.?[SA]|M\.?[SAB]")
_HIGH_SCHOOL = re.compile(r"(?:high|secondary) school|g\.?e\.?d\b", re.I)
_COLLEGE = re.compile(r"\b(?:university|college)\b| State$|\bCC$|\bU$|"
                      r"^(?:ASU|GCU|NAU|UNLV|UNR|UofA|U of A|MIT|CSN|UTI)$", re.I)
_SMALL = frozenset("of the and at for in de la & a an".split())
_DEGREE = re.compile(
    r"(?i:\b(?:high school |secondary school )?(?:diploma|equivalency)\b|\b(?:bachelor|master|associate|doctor)"
    r"(?:['’]?s)?(?: degree)?(?: of (?:applied )?(?:science|arts|business administration|fine arts|engineering|"
    r"nursing|education|general studies)\b)?|\bg\.?e\.?d\b\.?|\bcertificat(?:e|ion)\b|\bph\.?d\b\.?)|"
    r"(?<![A-Za-z])(?:B\.?S\.?(?:E\.?E|M\.?E|C\.?S|N|B\.?A)?|B\.?A|M\.?S\.?N?|M\.?A|A\.?A\.?S|A\.?A|A\.?S|A\.?G\.?S|"
    r"MBA|BBA|BFA|MFA|BSW|MSW)\.?(?![A-Za-z'’])")
# Words a field of study is named with. A field with any other word isn't told apart from something said about the
# degree ("AA Business Paused"), so its line is kept whole, with no level
_FIELD = frozenset("""science sciences arts art engineering technology technologies technician business administration
    management accounting finance economics marketing communication communications computer computers information
    systems
    system software hardware network networking cyber cybersecurity security data analytics statistics mathematics math
    applied physics chemistry biology biological biochemistry microbiology biotechnology biomedical environmental earth
    geology geography astronomy electrical electronic electronics mechanical mechatronics industrial civil chemical
    aerospace aeronautical aeronautics aviation automotive automation robotics manufacturing materials semiconductor
    microelectronics nanotechnology construction welding machining machinist hvac refrigeration plumbing carpentry
    electrician diesel nursing nurse health healthcare medical medicine pharmacy dental public social work human
    humanities
    services resources psychology sociology anthropology political government history english literature writing
    journalism languages language spanish french german philosophy religion theology music theater theatre dance film
    media graphic design fashion interior architecture photography culinary hospitality tourism restaurant hotel food
    nutrition kinesiology exercise sports sport physical therapy therapist occupational education elementary secondary
    early childhood special teaching criminal justice law legal paralegal assistant aide fire emergency forensic
    agriculture agricultural
    animal veterinary horticulture forestry sustainability energy solar power supply chain logistics operations quality
    project international global relations liberal general interdisciplinary cosmetology barbering esthetics massage
    phlebotomy assisting billing coding laboratory lab radiology imaging respiratory surgical digital web programming
    development developer game mobile office administrative american gender ethnic studies studio fine performing
    process control controls instrumentation maintenance forklift safety truck driving commercial heavy equipment
    building trades real estate insurance entrepreneurship leadership organizational organisational ecology marine
    wildlife natural resource urban planning rural community family consumer textile printing publishing broadcasting
    linguistics speech pathology audiology epidemiology biostatistics neuroscience genetics zoology botany""".split())
# ...and those of them that may say something else beside a degree ("Working on", "left early")
_FIELD_UNSURE = frozenset("applied studies work early process project special general teaching".split())
_FIELD_JOINS = frozenset("and of in the & / with".split())
_FIELD_STARTS = re.compile(r"\s{0,3}[,:(]\s{0,3}(?:major(?:ed)?(?: in)?:?\s{1,3})?|\s{1,3}[–—\-]\s{1,3}|"
                           r"\s{1,3}(?:in|of)\s{1,3}(?:the\s)?|\s{1,3}", re.I)
_FIELD_WORDS_AT = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*|[&/]")
_MAJOR = re.compile(r"^(?:major|field(?: of study)?|program of study)\s{0,3}:\s{0,3}", re.I)
_MINOR = re.compile(r"\b(?:minor|(?:with an? )?(?:emphasis|concentration|speciali[sz]ation|focus))(?: in)?"
                    r"\s{0,2}:?\s", re.I)
# What may stand beside a degree and still leave it plainly finished
_FINE = re.compile(
    r"\b(?:graduated|graduation(?: date)?|graduate|conferred|awarded|earned|received|completed|completion|class of|"
    r"(?:with )?(?:(?:high(?:est)?|great) )?(?:hono[u]?rs|distinction)|(?:(?:summa|magna) )?cum laude|valedictorian|"
    r"salutatorian|(?:dean|president|provost)['’]?s? list|degree|major(?:ed)?|dates?|"
    r"(?:high )?school|college|university|online|campus|(?:cumulative |overall |major )?gpa)\b|"
    r"\b[0-4]\.\d{1,3}(?:\s?/\s?[45](?:\.0{1,2})?)?(?![\d.])", re.I)
# ("Associate, general education completed": a part of it was)
_A_PART_DONE = re.compile(r"\bgen(?:eral|\.)? (?:ed|education|studies)\b\.? (?:\w{1,20} ){0,2}"
                          r"(?:completed?|done|finished|only|met|credits?|courses?|classes|requirements?)\b", re.I)
_MARKED = re.compile(r"[*†‡]")  # (a note somewhere says more of it)
_FINE_JOINS = frozenset("in of the and from at with on a an".split())
_LETTERS = re.compile(r"[^\W_]+")
# Words that say a school wasn't finished, or may not have been: a line with one goes with its degree's
_NOT_DONE = re.compile(r"\b(in[\s-]pro(?:gress|cess(?! \w))|expected|anticipated|course ?work|towards?|pursuing|"
                       r"candidate|incomplete|unfinished|no|not|never|did|didn[’']?t|attended|attending|enrolled|current(?:ly)?|credits?|"
                       r"hours|units|withdr[ae]w|dropped|some|ongoing|present|graduating|pending|studies|studied|"
                       r"partial(?:ly)?|program(?:me)?|left|early|short|transfer\w{0,4}|hold|paused?|classes|"
                       r"working on|student|freshman|sophomore|junior|senior|before|until|stopped|break|leave|"
                       r"years?|semesters?|quarters?|terms?|remaining|away|will|soon)\b", re.I)
_SAYS_NO = re.compile(r"\b(?:no|not|never|cannot|\w{2,6}n[’']t|unable|left|quit|dropped|withdr[ae]w|stopped|failed|"
                      r"discontinued|incomplete|unfinished|on hold|transferred|lacked|short|still in|ran out)\b", re.I)
_A_COLLEGE = re.compile(r"\b(?:college|university)\b", re.I)
_ASIDE = re.compile(r"^\s{0,3}(?:relevant |related )?(?:coursework|courses|classes|activities|clubs?|projects?|"
                    r"sports)\b\s{0,3}(?:included?|taken)?\s{0,3}:", re.I)
_COURSES = re.compile(r"(?:relevant |related )?course ?work\b", re.I)
_TO_COME = re.compile(r"\b(?:expected|anticipated|graduating|graduation|class of|until|by|since|started)\b", re.I)
_EXPECTED = re.compile(rf"\b(?:expected|anticipated|graduating|graduation)\b(?: (?:graduation|completion|in|date))?"
                       rf"\s{{0,2}}:?\s{{0,2}}({_ONE})", re.I)
_LOOSE_ENDS = re.compile(r"\s{0,4}[|•·\t–—;,]\s{0,4}|\s{1,4}-\s{1,4}")


def _school_name(line: str) -> str:
    """The school a line names, if it plainly names one: a part with a school's word or a school's short name, and
    nothing in it but a name's words. Of a university and a school inside it, the university."""
    if campus := _CAMPUSES.search(line):
        if _known_town(campus[2], _STATE_CODES[(campus[1] or "California").casefold()]):
            return campus.group()
    found: list[str] = []
    for part in _SCHOOL_APART.split(_bare(_unplace(_SCHOOL_KIND.sub("\t", line))[0])):
        part = _BEFORE_SCHOOL.sub("", _undated(part).strip(" ,.-•\t")).strip(" ,.-•\t")
        if (degree := _DEGREE.match(part)) and not _field_at(part[degree.end():].strip())[0]:
            part = part[degree.end():].strip()  # ("B.S.E.E. Example State University")
        if _STATE_SCHOOL.fullmatch(part):
            found.append(part)
            continue
        if not (_SCHOOL_WORD.search(part) or _SHORT_SCHOOL.search(part)) or _JUST_A_KIND.fullmatch(part) \
                or _A_CAMPUS.fullmatch(part):
            continue
        words = part.split()
        if any(not (w[0].isupper() or w[0].isdigit() or w.lower() in _SMALL) for w in words) \
                or _DEGREE.search(part) or _NOT_A_SCHOOL.search(part) or not _SCHOOL_WORD.search(part) \
                and " " in part and all(w.lower() in _FIELD for w in words[:-1]):
            return ""
        found.append(part)
    if len(found) > 1:
        found = [x for x in found if not _A_PART_OF_ONE.search(x)]
    return _one(found) or ""


def _beside_school(line: str, name: str) -> str:
    """A line without the school it names (a tab in its place), nor a part that says only where in it: a campus, a
    university's own school ("Example School of Business"), the state."""
    if not name:
        return _bare(_unplace(line)[0])
    at = line.find(name)
    line = _bare(_unplace(f"{line[:at]}\t{line[at + len(name):]}")[0] if at >= 0 else _unplace(line)[0])
    for part in _SCHOOL_APART.split(line):
        said = part.strip(" ,.-•\t")
        inside = _A_PART_OF_ONE.search(said) and _UNIVERSITY.search(name) and not _DEGREE.search(said) \
            and all(w[0].isupper() or w.lower() in _SMALL for w in said.split())
        if said and not _NOT_DONE.search(said) and not _NOT_A_SCHOOL.search(said) \
                and (inside or _A_CAMPUS.fullmatch(said) or _ITS_STATE.fullmatch(part.strip())):
            line = line.replace(part, "\t", 1)
    return line


def _field_at(text: str) -> tuple[str, int]:
    """The field of study the text begins with, in words that name one, and where it ends (0 for none). What follows
    it straight on, in words of another kind, is something said of the degree: the caller looks at it."""
    end = at = 0
    last = ""
    found = list(_FIELD_WORDS_AT.finditer(text))
    for n, word in enumerate(found):
        said = word.group().lower()
        if text[at:word.start()].strip() or word.start() and not last:
            break
        at = word.end()
        if said in _FIELD_JOINS:
            if not last:
                break
        # ("GED in process": the word names a field only beside another, as "process engineering" does)
        elif said == "process" and (not last or last in _FIELD_JOINS) and (
                n + 1 == len(found) or text[at:found[n + 1].start()].strip()
                or found[n + 1].group().lower() not in _FIELD - {"program"}):
            break
        elif said == "applied" and last and last not in _FIELD_JOINS and (
                n + 1 == len(found) or text[at:found[n + 1].start()].strip()):  # ("BS Biology applied": for it?)
            break
        elif all(w in _FIELD for w in said.split("-")) and (said != "studies" or last in _FIELD):
            end = at
        else:
            break
        last = said
    return text[:end].strip(), end


def _degree_and_field(line: str) -> tuple[str, str, str]:
    """The degree a line (its school, town and dates taken out) names, its field, and what else the line says."""
    found = _DEGREE.search(line)
    if not found:
        return "", "", line
    degree = found.group().strip(" ,")
    before, after = line[:found.start()], line[found.end():]
    field = ""
    if start := _FIELD_STARTS.match(after):
        field, end = _field_at(after[start.end():])
        if field:
            after = after[start.end() + end:]
    lead, end = _field_at(before.strip(" ,|–—-\t("))
    if lead and end == len(before.strip(" ,|–—-\t(")):
        if degree.lower().endswith(("certificate", "certification", "diploma")) and not before.rstrip().endswith(","):
            degree, before = f"{lead} {degree}", ""  # ("Welding Certificate": its words say what it is)
        elif not field:
            field, before = lead, ""
    return degree, field, f"{before}\t{after}"


def _unexplained(rest: str) -> bool:
    """Whether anything is left that may say how far a degree went."""
    rest = _FINE.sub(" ", rest)
    if minor := _MINOR.search(rest):
        _name_of, end = _field_at(rest[minor.end():])
        if end:
            rest = rest[:minor.start()] + rest[minor.end() + end:]
    return "?" in rest or "…" in rest or any(w.lower() not in _FINE_JOINS and w.lower() not in _FIELD - _FIELD_UNSURE
                                                     for w in _LETTERS.findall(rest))


def _whole(lines: list[str]) -> str:
    """What the resume says of a degree, in one line for its box: its words whole, without the dates that stand alone,
    cut after a word where it is longer than the box."""
    parts = [p if _TO_COME.search(p) else _undated(p)
             for x in lines for p in _LOOSE_ENDS.split(_without_spans(x))
             if _LETTERS.search(_undated(p)) and not _a_town(p)]
    said = _SPACES.sub(" ", ", ".join(p.strip(" ,|–—-\t") for p in parts)).strip().replace(", (", " (")
    most = 120
    return said if len(said) <= most else said[:most + 1].rsplit(" ", 1)[0].strip(" ,(")


def _joined(lines: list[str]) -> list[str]:
    """A section's lines, each that goes on from the one before (an open bracket, a small letter first) joined to it."""
    out: list[str] = []
    for line in lines:
        bare = _BULLET.sub("", line)
        goes_on = bare[:1].islower() or bool(out) and out[-1].count("(") > out[-1].count(")")
        if out and goes_on and len(out[-1]) + len(bare) <= 2 * LINE_MOST:
            out[-1] += " " + bare
        elif bare:
            out.append(bare)
    return out


_SCHOOL_LABEL = re.compile(r"^(?:school|institution|college)(?: name)?(?:\s{0,3}[:\t]|\s)\s{0,3}(?=[A-Z])", re.I)
_DEGREE_LABEL = re.compile(r"^(?:qualification|degree|diploma|program)(?: (?:earned|name))?(?:\s{0,3}[:\t]|\s)\s{0,3}"
                           r"(?=[A-Z])", re.I)
_DATES_LABEL = re.compile(r"^(?:dates?|years?)(?: attended)?(?:\s{0,3}[:\t]|\s)\s{0,3}", re.I)


def _only_when(line: str) -> bool:
    """Whether a line says when, and nothing else."""
    return bool(_SINGLE.search(line)) and not _LETTERS.search(_undated(line))


def _in_order(lines: list[str]) -> list[str]:
    """A schools section's lines, a form's labels taken off ("School", "Qualification"), and where each school's dates
    stand above it (the section starts with some), each put under the line that follows it."""
    if any(map(_SCHOOL_LABEL.match, lines)) and any(map(_DEGREE_LABEL.match, lines)):
        lines = [_SCHOOL_LABEL.sub("", _DEGREE_LABEL.sub("", _DATES_LABEL.sub("", x))) for x in lines]

    if not lines or not _only_when(lines[0]):
        return lines
    out: list[str] = []
    held: list[str] = []
    for line in lines:
        if _only_when(line):
            held.append(line)
        else:
            out += [line, *held]
            held = []
    return out


def _time_there(lines: list[str]) -> tuple[str, str]:
    """When someone was at a school: from the lines given, only where they agree."""
    if begun := next((m for x in lines if (m := _OPEN.search(x))), None):  # ("2015 -": no end is said)
        return _date(begun[1]) if len(lines) == 1 else "", ""
    spans = list(dict.fromkeys(s[:2] for x in lines if (s := _span(x))))
    if len(spans) > 1:
        return "", ""
    start, end = spans[0] if spans else ("", "")
    singles = list(dict.fromkeys(_lone_date(m) for x in lines for m in _SINGLE.findall(_without_spans(x))))
    if spans:  # ("2015 - 2019", then "Graduated May 2019")
        closer = [s for s in singles if s.startswith(end)]
        return start, closer[0] if len(singles) == len(closer) == 1 else end
    return "", singles[0] if len(singles) == 1 else ""


def _without_spans(line: str) -> str:
    for pattern in (_RANGE, _ONE_YEAR, _SINCE):
        line = pattern.sub("\t", line)
    return line


def _schools(lines: list[str]) -> list[dict[str, Any]]:
    lines = _in_order(_joined(_under_columns(lines, _SCHOOL_COLUMN)))
    named = {i: name for i, x in enumerate(lines) if not _ASIDE.match(x) and (name := _school_name(x))}
    if not named:
        return []
    order = sorted(named)

    def says_no(i: int) -> bool:
        """Whether a line ("Attended college, no degree") may be about the school over it, and counts there: never
        one about a college against a high school's diploma, or a GED, over it."""
        over = lines[max((j for j in named if j < i), default=i):i]
        return bool(_SAYS_NO.search(lines[i])) and not (
            _A_COLLEGE.search(lines[i]) and any(map(_HIGH_SCHOOL.search, over))
            and not any(map(_UNIVERSITY_DEGREE.search, over)))

    # (a line about a school the desk can't name for sure: whatever it says, it isn't the school before or after)
    foreign = {i for i, x in enumerate(lines) if i not in named and not _ASIDE.match(x) and _a_school(x)
               and not says_no(i)}
    bare = [_beside_school(x, named.get(i, "")) for i, x in enumerate(lines)]
    read = [_degree_and_field(_undated(x)) for x in bare]
    degreed = [bool(r[0]) and i not in foreign for i, r in enumerate(read)]

    def stranger(i: int) -> bool:
        """A line that may name a school the desk can't tell is one: what stands past it isn't this school's."""
        words = _undated(bare[i])
        return i in foreign or i not in named and not degreed[i] and bool(_LETTERS.search(words)) \
            and _heading_like(lines[i]) and not _ASIDE.match(lines[i]) and not _NOT_DONE.search(words) \
            and _unexplained(words) and not _field_line(words) and not _a_town(words)

    # (is a degree written above its school, or below it? by the first line that is either)
    first = next((i for i in range(len(lines)) if i in named or degreed[i] or stranger(i)), 0)
    above = first not in named and degreed[first]
    out: list[dict[str, Any]] = []
    taken = 0
    for n, i in enumerate(order):
        following = order[n + 1] if n + 1 < len(order) else len(lines)
        start, stop = i, following
        if above:
            stop = next((j for j in range(i + 1, following) if degreed[j] or stranger(j)), following)
            start = i
            while start > taken and not stranger(start - 1):
                start -= 1
        else:
            for j in range(i + 1, following):
                # (another school's name, and its degree)
                if j in foreign or stranger(j) and any(degreed[j + 1:following]):
                    stop = j
                    break
        taken = stop
        block = list(range(start, stop))
        at = [j for j in block if degreed[j] and not _of_another(read[j][0], named[i], j == i)]
        # (more than one of a school's own: a university's degrees; any other may be another school's)
        at = [j for j in at if j == at[0] or _UNIVERSITY_DEGREE.match(read[j][0]) and _UNIVERSITY.search(named[i])]
        # one row a degree: "Example University / MS, 2020 / BS, 2018"
        for k, j in enumerate(at or [i]):
            mine = [x for x in block if x not in at or x == j]
            if len(at) > 1:  # (a line past another degree is that one's; the school's own line is everybody's)
                low, high = at[k] if k else start, at[k + 1] if k + 1 < len(at) else stop
                mine = [x for x in mine if x == i or low <= x < high]
            row = _school(named[i], i, j if at else None, mine, lines, bare, read)
            if not (_COURSES.match(lines[i]) and any(o["school"] == row["school"] for o in out)):
                out.append(row)  # (coursework said again of a school already read is no school of its own)
    return out


def _a_school(line: str) -> bool:
    """Whether a line speaks of some school by name."""
    return any(_SCHOOL_WORD.search(p) and not _JUST_A_KIND.fullmatch(p.strip(" ,.-•\t"))
               for p in _SCHOOL_APART.split(_unplace(_SCHOOL_KIND.sub("\t", _undated(line)))[0]))


def _of_another(degree: str, school: str, same_line: bool) -> bool:
    """Whether a degree on a line of its own can't be this school's: a high school's under a university or a college."""
    return not same_line and bool(_HIGH_SCHOOL.match(degree)) and bool(_COLLEGE.search(school)) \
        and not _HIGH_SCHOOL.match(school)


def _field_line(words: str) -> bool:
    """Whether a line is a field of study alone ("Electrical Engineering", "Major: Biology")."""
    said = _MAJOR.sub("", words.strip(" ,|–—-\t"))
    field, end = _field_at(said)
    return bool(field) and end == len(said)


def _school(name: str, i: int, at: int | None, block: list[int], lines: list[str], bare: list[str],
            read: list[tuple[str, str, str]]) -> dict[str, Any]:
    """One school's row: its degree with a level to come (clean_draft's) only where nothing in its lines is left
    unexplained; else the whole of what the resume says of the degree, and none."""
    dated = [j for j in block if _SINGLE.search(bare[j])]
    # (a date is the school's on the degree's line or its own, or where a line says nothing but when)
    theirs = [j for j in dated if j == at] or [j for j in dated if j == i]
    alone = [j for j in dated if j not in (at, i) and not _unexplained(_undated(bare[j]))
             and "list" not in bare[j].lower()]
    # (and "expected graduation May 2028" says when, whatever else the line says)
    coming = [found[1] for j in block if j not in (*theirs, *alone) and (found := _EXPECTED.search(bare[j]))]
    start, end = _time_there([*(lines[j] if _OPEN.search(lines[j]) else bare[j] for j in [*theirs, *alone]), *coming])
    degree = field = ""
    left: list[int] = []
    for j in block:
        rest = read[j][2] if j == at else _undated(bare[j])
        if j == at:
            degree, field = read[j][:2]
        elif at is not None and not field and _field_line(rest):
            field, rest = _MAJOR.sub("", rest.strip(" ,|–—-\t")), ""
        if not _a_town(rest) and _unexplained(rest) or _OPEN.search(lines[j]) or _MARKED.search(bare[j]) \
                or _A_PART_DONE.search(bare[j]):
            left.append(j)
    to_come = any(profile_setup._not_ended(_date(m)) for j in block for m in _SINGLE.findall(bare[j]))
    if left or to_come or end == "present":
        said = [bare[j] for j in block
                if j == at or j in left and not _ASIDE.match(bare[j])
                and (_NOT_DONE.search(bare[j]) or _A_PART_DONE.search(bare[j]))]
        return {"school": name, "degree": _whole(said), "field": "", "start": start, "end": end, "unfinished": True}
    return {"school": name, "degree": degree, "field": field, "start": start, "end": end, "unfinished": False}


# ------------------------------------------------------------------ the whole
def draft_of(heads: list[str], body: list[str]) -> dict[str, Any]:
    """What these lines state, as profile_setup.clean_draft takes a reading."""
    # (a web page's dates set to the right come first of all in its PDF, tied to nothing)
    at = next((i for i, x in enumerate(body) if not _only_when(x)), len(body))
    sec, contacts = _sections(body[at:])
    # (a second page's heading says the name again; a headline, "Warehouse Associate", may be a job's title below too)
    top = {x for x in [*heads[:3], *sec["top"][:3]] if _name_said(x) or not _ROLE.search(x)}
    top -= {x for x in sec["top"][1:3] if _ROLE.search(x)}
    jobs = [x for x in sec["jobs"] if x not in top]
    return profile_setup.clean_draft({**_person(heads, sec["top"], contacts), "jobs": _jobs(jobs),
                                      "schools": _schools(sec["schools"])})


def read(path: Path) -> dict[str, Any]:
    """What the resume at `path` states, in the shape profile_setup.clean_draft returns. A ReadError, in words for the
    person, for a file it can't read: too big or long, too slow, locked, a picture, or not what its name says."""
    out: list[Any] = []
    until = time.monotonic() + SECONDS_MOST

    def work() -> None:
        try:
            out.append(draft_of(*_lines(path, until)))
        except ReadError as e:
            out.append(e)
        except Exception:  # (whatever a broken file raises: never its words, which may be the resume's)
            out.append(ReadError(UNREADABLE))

    reading = threading.Thread(target=work, name="resume-read", daemon=True)
    reading.start()
    reading.join(SECONDS_MOST)
    with contextlib.suppress(IndexError):
        if isinstance(out[0], ReadError):
            raise ReadError(str(out[0]))
        return out[0]
    raise ReadError(TOO_SLOW)

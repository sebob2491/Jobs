"""List updates between versions (design E1): the data files that change more often than the desk does, fetched from the
repository's own `data-pack` Release. A pack holds the files `config.pack_member` names: `desk_handled.yaml`, the
employer lists (`companies.yaml`, `lists/<name>.yaml`), the common questions (`question_bank.yaml`) and the towns
(`places.yaml`), each checked against a strict schema written below.

Trust model:
1. The desk fetches only two fixed files of one Release (`data-pack`) of the repository its own installed `plugin.json`
   names, over https with TLS checked, following redirects only to https; nothing it is sent changes where it fetches
   from.
2. The `.sha256` file sits beside the archive on the same Release, so it proves only that the archive arrived whole and
   is the one published with it: it does not prove who published it. Whoever can change this repository's Releases
   (its owner, a stolen token, GitHub itself) can change both, exactly as for the Update button's installer.
3. What a pack can do is limited by the installed code, not by the pack: it is data only, checked against a strict
   schema written in code, and a pack that fails any check is thrown away whole while the shipped files stay in use.
4. A pack never goes backwards (older than the one in use, or built before the installed version) and never runs in
   practice mode, in the live check, in a copy run from the source code or while a job is being filled.
5. The person can turn it off in Settings, which deletes it and goes back to the lists that came with their version.

What a tampered pack could do: show or hide employers' openings under the "Only where the desk goes all the way"
switch and change the order jobs are queued in (desk.py's `usual_systems` and `likely_order` read
`desk_handled.yaml`); add employers whose openings are searched on a job system's own shared domain where no password
is ever typed (a Greenhouse or Lever board anyone can open), so fake openings could appear in the list, which the desk
fills, if the person chose one and pressed Apply, as it does for any link they paste; remove or rename employers on
the lists (the lists that came with the version can't be removed); reword a common question's `ask`; add new common
questions (never about self-identification, pay or records, never matching the labels the bank must never take); move
towns ("Within N miles"). It can never name an employer's own site, or a new host on any system with a saved password,
that the lists that came with this version don't (`password_for` and `PASSWORD_SITES` are code, and a site that isn't
a job system's never gets a password); add a mail sender the desk takes a code from, or another name by which a
question is taken to name an employer (`aliases`, `mail_domains`, `related` are only the installed ones); change a
common question's pattern, kind or choices that the installed copy has (an answer already given follows its id's
pattern); or change what the desk fills, presses, agrees to, ticks or submits (`never.py`, notices, cookie and account
rules are code). Nothing in a pack is ever run, imported, formatted into a command or used as a path.

The pack (format 1) is one ZIP_STORED file with `manifest.json` and the data files, built the same every time
(`pack_bytes`); `config.data_file`, `config.pack_lists` are what read a pack in use; the live check and practice by
environment (`JOB_APPLY_NEVER_SUBMIT=1`) read only the files that came with the plugin.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import shutil
import time
import unicodedata
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import yaml

from . import config, updates

log = logging.getLogger("job_apply.datapack")

TAG = updates.DATA_TAG  # the dedicated Release's tag
ARCHIVE = updates.DATA_ARCHIVE
CHECKSUM = updates.DATA_CHECKSUM
FORMAT = 1
# the first version whose code reads this format and these files (raised by hand only when a schema changes)
MIN_PLUGIN = "0.4.21"
FILES = config.pack_member  # the check of the data files a pack may hold
MAX_ARCHIVE = 2 * 1024 * 1024  # bytes
MAX_MEMBER = 1024 * 1024  # bytes, each member as stored
MAX_MEMBERS = 40
CHECK_EVERY = 24 * 3600  # at most once a day
RETRY_SOON = 3600  # after a checksum that didn't match (a Release caught mid-upload)
TOTAL_TIMEOUT = 120  # seconds for one whole look
FOLDER = config.PACK_FOLDER  # under config.home()
MANIFEST = "manifest.json"
_CHECKSUM_LINE = re.compile(r"([0-9a-f]{64})  job-apply-data\.zip\n?")
_VERSION = updates._VERSION
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SHA = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_KEYS = {"format", "version", "date", "sha", "plugin", "min_plugin", "files"}
HANDLED_MAX_NAMES = 500
HANDLED_MAX_NAME = 120
HANDLED_MAX_AS_OF = 300


class PackRefused(Exception):
    """A pack that failed a check: a short English phrase for the log only, never shown on the page."""


# ------------------------------------------------------------ building (the workflow's scripts/data_pack.py)
def _member(name: str, data: bytes) -> tuple[zipfile.ZipInfo, bytes]:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_STORED
    info.create_system = 3
    info.external_attr = 0o644 << 16
    return info, data


def pack_bytes(files: dict[str, bytes], *, sha: str, time: int, plugin: str) -> bytes:
    """The archive for `files` built from commit `sha` made at epoch `time` (UTC), with plugin.json's `plugin` version:
    the same bytes every time for the same input."""
    stamp = datetime.datetime.fromtimestamp(time, datetime.timezone.utc)
    manifest = {"format": FORMAT, "version": stamp.strftime("%Y.%m%d.%H%M%S"), "date": stamp.strftime("%Y-%m-%d"),
                "sha": sha, "plugin": plugin, "min_plugin": MIN_PLUGIN,
                "files": {name: hashlib.sha256(files[name]).hexdigest() for name in sorted(files)}}
    members = [_member(MANIFEST, (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode("utf-8"))]
    ordered = [n for n in config.PACK_FIXED if n in files] + sorted(n for n in files if n not in config.PACK_FIXED)
    members += [_member(name, files[name]) for name in ordered if FILES(name)]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
        for info, data in members:
            zf.writestr(info, data)
    return out.getvalue()


# ------------------------------------------------------------ validating
class _Strict(yaml.SafeLoader):
    """safe_load's, refusing any alias: an anchor with no alias expands nothing, so this alone stops a file that
    multiplies itself as it loads."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("aliases are refused")
        return super().compose_node(parent, index)


def _check_handled(data: bytes) -> None:
    try:
        top = yaml.load(data.decode("utf-8"), Loader=_Strict)
    except (yaml.YAMLError, UnicodeDecodeError, RecursionError) as e:
        raise PackRefused("desk_handled.yaml can't be read") from e
    if not isinstance(top, dict) or not set(top) <= {"as_of", "employers"} or "employers" not in top:
        raise PackRefused("desk_handled.yaml has other keys")
    as_of = top.get("as_of")
    if "as_of" in top and (not isinstance(as_of, str) or len(as_of) > HANDLED_MAX_AS_OF):
        raise PackRefused("desk_handled.yaml's as_of is wrong")
    names = top["employers"]
    if not isinstance(names, list) or not 1 <= len(names) <= HANDLED_MAX_NAMES:
        raise PackRefused("desk_handled.yaml's employers list is the wrong size")
    seen: set[str] = set()
    for name in names:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= HANDLED_MAX_NAME:
            raise PackRefused("an employer's name is the wrong length")
        if any(unicodedata.category(c) in ("Cc", "Cf") for c in name):
            raise PackRefused("an employer's name holds a control character")
        key = name.strip().casefold()
        if key in seen:
            raise PackRefused("an employer is listed twice")
        seen.add(key)


# ------------------------------------------------------------ the schemas (strict: what isn't named refuses the pack)
LIST_MAX_ENTRIES = 400
NAME_MIN, NAME_MAX = 2, 80  # (the brief said 3: the lists have "EY")
URL_MAX = 300
SEARCH_TEXT_MAX = 300
SEARCH_ITEMS_MAX = 20
SEARCH_KEYS_MAX = 10
SEARCH_DEPTH_MAX = 3
SITES_MAX = 200
NAMES_MAX = 20  # aliases, mail domains and related names an entry lists
LIST_KEYS = {"name", "careers_url", "ats", "confidence", "search", "no_search", "az_sites", "nv_sites", "aliases",
             "mail_domains", "related"}
LIST_REQUIRED = {"name", "careers_url", "ats", "confidence"}
BANK_MAX_ENTRIES = 200
BANK_KEYS = {"id", "example", "ask", "match", "kind", "choices", "seen"}
BANK_KIND = {"choice", "text"}
PLACES_MAX_STATES = 60
PLACES_MAX_TOWNS_A_STATE = 3000
PLACES_MAX_TOWNS = 5000
_BAD_SUFFIXES = (".local", ".internal", ".localhost", ".test", ".example", ".invalid", ".arpa")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
_SEARCH_KEY = re.compile(r"[A-Za-z0-9_]{1,30}")
_BANK_ID = re.compile(r"[a-z0-9_]{1,40}")
_BACKREF = re.compile(r"\\[1-9]|\(\?P=")
_REPEATED_GROUP = re.compile(r"\)(?:[*+]|\{\d*,)")


def _load_yaml(data: bytes, name: str) -> Any:
    try:
        return yaml.load(data.decode("utf-8"), Loader=_Strict)
    except (yaml.YAMLError, UnicodeDecodeError, RecursionError, ValueError) as e:
        raise PackRefused(f"{name} can't be read") from e


def _text(value: Any, low: int, high: int, what: str) -> str:
    """A string of `low` to `high` characters once stripped, with no control or invisible character."""
    if not isinstance(value, str) or not low <= len(value.strip()) <= high:
        raise PackRefused(f"{what} is not text of the right length")
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in value):
        raise PackRefused(f"{what} holds a control character")
    return value


def _whole(value: Any, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise PackRefused(f"{what} is not a whole number in range")
    return value


def _number(value: Any, low: float, high: float, what: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise PackRefused(f"{what} is not a number in range")
    return float(value)


def _mapping(value: Any, allowed: set[str], what: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value) or not set(value) <= allowed:
        raise PackRefused(f"{what} has other keys")
    return value


class _Reference:
    """What the installed copy ships (read from its own data folder, never from the pack): the hosts its employer lists
    name, each employer's other names and mail domains by autofill.norm of its name, and the common questions by id."""

    def __init__(self) -> None:
        self._hosts: set[str] | None = None
        self._mail: dict[str, set[str]] = {}
        self._aliases: dict[str, set[str]] = {}
        self._related: dict[str, set[str]] = {}
        self._bank: dict[str, dict[str, Any]] | None = None

    def _read(self, path: Path) -> Any:
        try:
            return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            raise PackRefused("the installed data can't be read") from e

    @property
    def hosts(self) -> set[str]:
        """Every host (with a dot) the installed lists' `careers_url` and `search` values name."""
        if self._hosts is None:
            from .autofill import norm

            data = config.PLUGIN_ROOT / "data"
            files = [data / "companies.yaml", *sorted((data / "lists").glob("*.yaml"))]
            hosts: set[str] = set()
            for path in files:
                for c in (self._read(path).get("companies") or []):
                    if not isinstance(c, dict):
                        continue
                    for text in _strings([c.get("careers_url"), c.get("search")]):
                        hosts |= {h for h in _hosts_in(text, strict=False) if "." in h}
                    key = norm(c.get("name"))
                    self._mail.setdefault(key, set()).update(
                        d.strip().lower() for d in c.get("mail_domains") or [] if isinstance(d, str))
                    for kind, table in (("aliases", self._aliases), ("related", self._related)):
                        table.setdefault(key, set()).update(
                            norm(a) for a in c.get(kind) or [] if isinstance(a, str))
            self._hosts = hosts
        return self._hosts

    @property
    def mail(self) -> dict[str, set[str]]:
        """Each installed employer's mail domains, by norm of its name."""
        _ = self.hosts
        return self._mail

    def others(self, kind: str) -> dict[str, set[str]]:
        """Each installed employer's `aliases` or `related` names (as norm writes them), by norm of its name."""
        _ = self.hosts
        return self._aliases if kind == "aliases" else self._related

    @property
    def bank(self) -> dict[str, dict[str, Any]]:
        if self._bank is None:
            entries = self._read(config.PLUGIN_ROOT / "data" / "question_bank.yaml").get("questions") or []
            self._bank = {str(e["id"]): e for e in entries if isinstance(e, dict) and "id" in e}
        return self._bank


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _hosts_in(text: str, *, strict: bool) -> list[str]:
    """The host a string names: an address (`https://host/...`, or `//host/...`) or text that reads as `host/...`; none
    for other text (words with a space, a number). `strict` refuses an address that isn't https, one with a user name
    or a port, and one whose host isn't plainly a host name."""
    text = text.strip()
    if "://" in text:
        scheme, _, rest = text.partition("://")
        if strict and scheme != "https":
            raise PackRefused("an address that isn't https")
    elif text.startswith("//"):
        rest = text[2:]
    else:
        if re.search(r"\s", text):
            return []
        rest = text
        if "." not in re.split(r"[/?#]", rest, maxsplit=1)[0]:
            return []
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    host = authority.lower()
    if strict and ("@" in authority or ":" in authority or "\\" in text):
        raise PackRefused("an address with a user name, a port or a backslash")
    if not _HOST.fullmatch(host):
        if strict and ("://" in text or text.startswith("//") or "." in authority):
            raise PackRefused("an address whose host isn't a host name")
        return [host] if host and not strict else []
    return [host]


def _check_host(host: str, reference: _Reference) -> None:
    """The host rule: a public name (no IP, no local name), that the installed lists already name, or a job system's own
    shared domain where the desk never types a saved password (and that isn't a job board)."""
    from . import ats, pipeline

    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise PackRefused("an IP address")
    if "." not in host or host == "localhost" or host.endswith(_BAD_SUFFIXES):
        raise PackRefused("a host that isn't a public name")
    if host in reference.hosts:
        return
    url = f"https://{host}/"
    system = ats.shared_system(url)
    if system is None or system in ats.JOB_BOARDS or pipeline.password_for(url) is not None:
        raise PackRefused("a site the installed lists don't name")


def _check_addresses(text: str, reference: _Reference) -> None:
    for host in _hosts_in(text, strict=True):
        _check_host(host, reference)


# a search's text that is a job system's token (a board's name), never an address: every other kind's top-level text
# is a host or an address, and so is a field called any of HOST_KEYS (searchers build a request's host from those)
TOKEN_KINDS = {"greenhouse", "lever", "smartrecruiters", "applicantstack", "icims", "paycom", "jobvite", "neogov"}
# (Oracle's `site` is a token, not a host)
HOST_KEYS = {"host", "url", "site", "domain", "base", "api", "endpoint", "cloud", "server"}
_PLAIN_TOKEN = re.compile(r"[A-Za-z0-9_-]*(?:/[A-Za-z0-9_-]+)*")
_DOTTED = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_NOT_IN_WORDS = re.compile(r"[/\\@:?#%{}<>|;=]")


def _check_search_text(value: str, hostish: bool, reference: _Reference) -> None:
    """Text in a search is a host or an address (checked by the host rule), a plain token (letters, digits, - and _, and
    / between them), or words (no character an address is made of; any dotted word in them checked as a host)."""
    _text(value, 0, SEARCH_TEXT_MAX, "a search's text")
    text = value.strip()
    if "://" in text or text.startswith("//"):
        if not _hosts_in(text, strict=True):
            raise PackRefused("an address with no host")
        _check_addresses(text, reference)
    elif hostish:
        hosts = _hosts_in(text, strict=True)
        if not hosts:
            raise PackRefused("a search wants a host or an address here")
        for host in hosts:
            _check_host(host, reference)
    elif re.search(r"\s", text):
        if _NOT_IN_WORDS.search(text):
            raise PackRefused("a search's words hold part of an address")
        for word in _DOTTED.findall(text):
            _check_host(word.lower(), reference)
    elif _PLAIN_TOKEN.fullmatch(text):
        return
    else:
        hosts = _hosts_in(text, strict=True)
        if not hosts:
            raise PackRefused("a search's text isn't a token, words or an address")
        for host in hosts:
            _check_host(host, reference)


def _check_search_value(value: Any, depth: int, reference: _Reference, kind: str, hostish: bool = False) -> None:
    if value is None:
        raise PackRefused("a search holds an empty value")
    if isinstance(value, bool):
        return
    if isinstance(value, str):
        _check_search_text(value, hostish, reference)
    elif isinstance(value, int):
        _whole(value, -(10**15), 10**15, "a search's number")
    elif isinstance(value, float):
        _number(value, -1e15, 1e15, "a search's number")
    elif isinstance(value, list):
        if depth >= SEARCH_DEPTH_MAX or len(value) > SEARCH_ITEMS_MAX:
            raise PackRefused("a search's list is too deep or too long")
        for item in value:
            _check_search_value(item, depth + 1, reference, kind, hostish)
    elif isinstance(value, dict):
        if depth >= SEARCH_DEPTH_MAX or len(value) > SEARCH_KEYS_MAX:
            raise PackRefused("a search's mapping is too deep or too big")
        for k, v in value.items():
            if not isinstance(k, str) or not _SEARCH_KEY.fullmatch(k):
                raise PackRefused("a search's key is not a plain word")
            host_field = k.lower() in HOST_KEYS and (k, kind) != ("site", "oracle")
            _check_search_value(v, depth + 1, reference, kind, host_field)
    else:
        raise PackRefused("a search holds something that isn't data")


def _check_search(search: Any, reference: _Reference) -> None:
    from .search import BROWSER_SEARCHES, SEARCHERS

    if not isinstance(search, dict) or len(search) != 1:
        raise PackRefused("a search must name exactly one kind")
    kind = next(iter(search))
    if not isinstance(kind, str) or kind not in set(SEARCHERS) | BROWSER_SEARCHES:
        raise PackRefused("a search of a kind this version doesn't have")
    _check_search_value(search[kind], 0, reference, kind,
                        hostish=isinstance(search[kind], str) and kind not in TOKEN_KINDS)


def _check_other_names(entry: dict[str, Any], key: str, shipped: set[str], what: str) -> None:
    """`aliases`, `related` and `mail_domains`: only those the installed entry of the same name already has."""
    from .autofill import norm

    value = entry.get(key)
    if value is None and key not in entry:
        return
    if not isinstance(value, list) or len(value) > NAMES_MAX:
        raise PackRefused(f"{what} is not a short list")
    for item in value:
        text = _text(item, 1, 120, what)
        if (text.strip().lower() if key == "mail_domains" else norm(text)) not in shipped:
            raise PackRefused(f"{what} names one the installed lists don't")


def _check_companies(name: str, data: bytes, reference: _Reference) -> None:
    from . import ats
    from .autofill import norm

    top = _load_yaml(data, name)
    if not isinstance(top, dict) or set(top) != {"companies"}:
        raise PackRefused(f"{name} has other keys")
    entries = top["companies"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= LIST_MAX_ENTRIES:
        raise PackRefused(f"{name}'s employers are the wrong number")
    seen: set[str] = set()
    systems = set(ats.ATS_NAMES) | {"custom", "unknown"}
    for entry in entries:
        entry = _mapping(entry, LIST_KEYS, "an employer")
        if not LIST_REQUIRED <= set(entry):
            raise PackRefused("an employer lacks a name, address, system or confidence")
        who = _text(entry["name"], NAME_MIN, NAME_MAX, "an employer's name")
        if sum(c.isalpha() for c in who) < NAME_MIN:
            raise PackRefused("an employer's name has too few letters")
        key = norm(who)
        if key in seen:
            raise PackRefused("an employer is listed twice")
        seen.add(key)
        careers = _text(entry["careers_url"], 1, URL_MAX, "an employer's address")
        if not careers.startswith("https://"):
            raise PackRefused("an employer's address isn't https")
        _check_addresses(careers, reference)
        if not isinstance(entry["ats"], str) or entry["ats"] not in systems:
            raise PackRefused("an employer's job system is unknown")
        if entry["confidence"] not in ("high", "medium", "low"):
            raise PackRefused("an employer's confidence is unknown")
        if ("search" in entry) == ("no_search" in entry):
            raise PackRefused("an employer needs a search or why there is none, never both")
        if "search" in entry:
            _check_search(entry["search"], reference)
        else:
            _text(entry["no_search"], 1, SEARCH_TEXT_MAX, "an employer's no_search")
        for sites in ("az_sites", "nv_sites"):
            if sites in entry:
                _text(entry[sites], 1, SITES_MAX, f"an employer's {sites}")
        _check_other_names(entry, "aliases", reference.others("aliases").get(key, set()), "an alias")
        _check_other_names(entry, "related", reference.others("related").get(key, set()), "a related name")
        _check_other_names(entry, "mail_domains", reference.mail.get(key, set()), "a mail domain")


def _check_bank(data: bytes, reference: _Reference) -> None:
    top = _load_yaml(data, "question_bank.yaml")
    if not isinstance(top, dict) or set(top) != {"questions"}:
        raise PackRefused("question_bank.yaml has other keys")
    entries = top["questions"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= BANK_MAX_ENTRIES:
        raise PackRefused("the common questions are the wrong number")
    by_id: dict[str, dict[str, Any]] = {}
    for entry in entries:
        entry = _mapping(entry, BANK_KEYS, "a common question")
        bank_id = entry.get("id")
        if not isinstance(bank_id, str) or not _BANK_ID.fullmatch(bank_id) or bank_id in by_id:
            raise PackRefused("a common question's id is wrong or twice")
        for key, high in (("example", 300), ("ask", 300), ("match", 600)):
            _text(entry.get(key), 1, high, f"a common question's {key}")
        if entry.get("kind") not in BANK_KIND:
            raise PackRefused("a common question's kind is unknown")
        choices = entry.get("choices")
        if entry["kind"] == "choice":
            if not isinstance(choices, list) or not 1 <= len(choices) <= 12:
                raise PackRefused("a common question's choices are the wrong number")
            for choice in choices:
                _text(choice, 1, 60, "a choice")
        elif "choices" in entry:
            raise PackRefused("a text question has choices")
        if "seen" in entry:
            _whole(entry["seen"], 0, 100000, "a common question's seen")
        try:
            pattern = re.compile(entry["match"], re.I)
        except re.error as e:
            raise PackRefused("a common question's pattern doesn't compile") from e
        if not pattern.search(entry["example"]):
            raise PackRefused("a common question's pattern doesn't match its example")
        by_id[bank_id] = entry
    for bank_id, shipped in reference.bank.items():
        have = by_id.get(bank_id)
        if have is None:
            raise PackRefused("an installed common question is missing")
        if any(have.get(k) != shipped.get(k) for k in ("match", "kind", "choices")):
            raise PackRefused("an installed common question's pattern, kind or choices changed")
    new = [i for i in by_id if i not in reference.bank]
    if new:
        _check_new_questions(new, by_id)


def _check_new_questions(new: list[str], by_id: dict[str, dict[str, Any]]) -> None:
    from . import similar

    for bank_id in new:
        entry = by_id[bank_id]
        match = entry["match"]
        if _BACKREF.search(match) or _REPEATED_GROUP.search(match):
            raise PackRefused("a new common question's pattern could take too long")
        if any(re.search(match, label, re.I) for label in config.NOT_BANK_LABELS):
            raise PackRefused("a new common question takes a question that isn't the person's alone")
        for other_id, other in by_id.items():
            if other_id != bank_id and (re.search(match, other["example"], re.I)
                                        or re.search(other["match"], entry["example"], re.I)):
                raise PackRefused("a new common question overlaps another")
        if similar.sensitive(entry["example"]) or similar.sensitive(entry["ask"]):
            raise PackRefused("a new common question is about self-identification, pay or a record")


def _check_places(data: bytes, reference: _Reference) -> None:
    from .autofill import US_STATES, norm

    top = _load_yaml(data, "places.yaml")
    if not isinstance(top, dict) or not 1 <= len(top) <= PLACES_MAX_STATES:
        raise PackRefused("places.yaml has the wrong number of states")
    total = 0
    for state, entry in top.items():
        if not isinstance(state, str) or state not in US_STATES:
            raise PackRefused("places.yaml names a state that isn't one")
        entry = _mapping(entry, {"towns", "needs_state"}, "a state's places")
        towns = entry.get("towns")
        if not isinstance(towns, dict) or not 1 <= len(towns) <= PLACES_MAX_TOWNS_A_STATE:
            raise PackRefused("a state's towns are the wrong number")
        total += len(towns)
        if total > PLACES_MAX_TOWNS:
            raise PackRefused("too many towns")
        for town, at in towns.items():
            _text(town, 2, 60, "a town's name")
            if not isinstance(at, list) or len(at) != 2:
                raise PackRefused("a town's place isn't a latitude and a longitude")
            _number(at[0], 17, 72, "a latitude")
            _number(at[1], -180, -60, "a longitude")
        if "needs_state" in entry:
            needs = entry["needs_state"]
            known = {norm(t) for t in towns}
            if not isinstance(needs, list) or len(needs) > len(towns):
                raise PackRefused("needs_state isn't a list of the state's towns")
            for town in needs:
                if not isinstance(town, str) or norm(town) not in known:
                    raise PackRefused("needs_state names a town that isn't there")


def _check_file(name: str, data: bytes, reference: _Reference) -> None:
    if name == "desk_handled.yaml":
        _check_handled(data)
    elif name == "question_bank.yaml":
        _check_bank(data, reference)
    elif name == "places.yaml":
        _check_places(data, reference)
    else:  # (companies.yaml, lists/<name>.yaml: pack_member allows nothing else)
        _check_companies(name, data, reference)


def validate(archive: bytes, installed: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    """The manifest and the data files of `archive`, or PackRefused. Members are read with `zf.read(info)` after the
    checks on `info`; nothing is ever extracted by the archive's own names."""
    if len(archive) > MAX_ARCHIVE:
        raise PackRefused("archive too big")
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as e:
        raise PackRefused("not a zip") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise PackRefused("too many members")
        names = [i.filename for i in infos]
        if len(set(names)) != len(names):
            raise PackRefused("a name twice")
        for info in infos:
            if info.compress_type != zipfile.ZIP_STORED or info.file_size > MAX_MEMBER or info.flag_bits & 0x1:
                raise PackRefused("a member is compressed, encrypted or too big")
            if info.filename != MANIFEST and not FILES(info.filename):
                raise PackRefused("a member with a name that isn't expected")
        if MANIFEST not in names:
            raise PackRefused("no manifest")
        try:
            manifest = json.loads(zf.read(zf.getinfo(MANIFEST)).decode("utf-8"))
        except (ValueError, RecursionError, zipfile.BadZipFile) as e:
            raise PackRefused("manifest isn't JSON") from e
        _check_manifest(manifest, names)
        files: dict[str, bytes] = {}
        for name in names:
            if name == MANIFEST:
                continue
            data = zf.read(zf.getinfo(name))
            if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), manifest["files"][name]):
                raise PackRefused("a file's SHA-256 isn't the manifest's")
            files[name] = data
    if updates.newer(manifest["min_plugin"], installed):
        raise PackRefused("needs a newer plugin")
    if updates.newer(installed, manifest["plugin"]):
        raise PackRefused("built before this version")
    reference = _Reference()
    for name, data in files.items():
        _check_file(name, data, reference)
    return manifest, files


def _check_manifest(manifest: Any, names: list[str]) -> None:
    if not isinstance(manifest, dict) or set(manifest) != _KEYS:
        raise PackRefused("manifest keys")
    if type(manifest["format"]) is not int or manifest["format"] != FORMAT:
        raise PackRefused("manifest format")
    for key in ("version", "plugin", "min_plugin"):
        if not isinstance(manifest[key], str) or not _VERSION.fullmatch(manifest[key]):
            raise PackRefused(f"manifest {key}")
    date = manifest["date"]
    if not isinstance(date, str) or not _DATE.fullmatch(date):
        raise PackRefused("manifest date")
    try:
        datetime.date.fromisoformat(date)
    except ValueError as e:
        raise PackRefused("manifest date") from e
    if not isinstance(manifest["sha"], str) or not _SHA.fullmatch(manifest["sha"]):
        raise PackRefused("manifest sha")
    files = manifest["files"]
    if not isinstance(files, dict) or not all(FILES(n) for n in files):
        raise PackRefused("manifest files")
    for digest in files.values():
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise PackRefused("manifest file hash")
    data_names = {n for n in names if n != MANIFEST}
    if data_names != set(files):
        raise PackRefused("manifest and members differ")


# ------------------------------------------------------------ the pack in use
def folder() -> Path:
    return config.home() / FOLDER


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _in_use() -> dict[str, Any] | None:
    """The manifest of the pack config.data_file would use, or None."""
    use = config.pack_in_use()
    if use is None:
        return None
    return _read_json(use[0] / MANIFEST) or None


class DataPack:
    """Fetches, checks and installs the pack. `transport` (httpx) is the network's: tests hand in their own."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    # ------------------------------------------------------------ pace
    def _checked(self) -> dict[str, Any]:
        return _read_json(folder() / "checked.json")

    def _stamp(self, delay: float, *, due: bool = False) -> None:
        """The look just made, and when the next may be: `delay` seconds on (`due`: at once, the next tick)."""
        folder().mkdir(parents=True, exist_ok=True)
        now = time.time()
        config.write_text_atomic(folder() / "checked.json", json.dumps({"at": now, "next": 0 if due else now + delay}))

    def due_now(self) -> None:
        """The switch turned on: the next tick looks."""
        with contextlib.suppress(Exception):
            self._stamp(0, due=True)

    # ------------------------------------------------------------ looking
    def _may_look(self, kind: str, now: bool) -> bool:
        """The reasons not to look, in order (the first four are about who this is; the fifth the day's pace)."""
        if os.environ.get("JOB_APPLY_NO_UPDATE_CHECK") == "1" or config.never_submit():
            return False
        try:
            settings = config.Profile.load().settings
        except Exception:
            return False
        if not settings.data_updates:  # (off means off: a pack still on disk goes)
            self.remove()
            return False
        if settings.dry_run or settings.test_identity:
            return False
        if kind == "manual":  # (a copy run from the source code: a developer's checkout uses its own files)
            return False
        if not now:
            try:
                due = float(self._checked().get("next", 0))
            except (TypeError, ValueError):
                due = 0.0
            if due > time.time() + CHECK_EVERY:  # (a clock set forward and then put right: due, and stamped again)
                due = 0.0
            if time.time() < due:
                return False
        return True

    async def refresh(self, *, kind: str, filling: Callable[[], bool], now: bool = False) -> None:
        """Look for a newer pack and use it: at most once a day, never while a job is being filled. Any failure says
        nothing and changes nothing (the pack in use, or the shipped data, stays)."""
        if not self._may_look(kind, now) or filling():
            return
        try:
            await asyncio.wait_for(self._look(filling), TOTAL_TIMEOUT)
        except Exception as e:  # (anything: the network, a refused pack, the disk, the time: said nowhere but the log)
            log.info("List updates weren't taken (%s)", _why(e))
        finally:
            for left in folder().glob(".incoming-*"):
                shutil.rmtree(left, ignore_errors=True)

    async def _look(self, filling: Callable[[], bool]) -> None:
        folder().mkdir(parents=True, exist_ok=True)
        self._stamp(CHECK_EVERY)  # (first: a crash can't make it look at every tick)
        checksum_url, archive_url = updates.data_url(CHECKSUM), updates.data_url(ARCHIVE)
        if checksum_url is None or archive_url is None:
            return
        async with updates.client(self.transport) as client:
            line = (await updates.read(client, checksum_url, 1024)).decode("ascii", errors="replace")
            expected = _CHECKSUM_LINE.fullmatch(line)
            if expected is None:
                raise PackRefused("checksum file isn't one line")
            if _read_json(folder() / "current.json").get("archive_sha256") == expected[1] and _in_use() is not None:
                return
            archive = await updates.read(client, archive_url, MAX_ARCHIVE)
        digest = hashlib.sha256(archive).hexdigest()
        if not hmac.compare_digest(digest, expected[1]):
            self._stamp(RETRY_SOON)
            raise PackRefused("archive's SHA-256 isn't the checksum's")
        manifest, files = await asyncio.to_thread(validate, archive, config.plugin_version())
        in_use = _in_use()
        if in_use is not None and not updates.newer(manifest["version"], str(in_use.get("version"))):
            return  # (never lowers)
        if filling():
            self._stamp(0)  # (the next tick tries again)
            return
        try:
            if not config.Profile.load().settings.data_updates:  # (turned off meanwhile)
                return
        except Exception:
            return
        version = manifest["version"]
        incoming = folder() / f".incoming-{secrets.token_hex(8)}"
        incoming.mkdir()
        (incoming / MANIFEST).write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        for name, data in files.items():  # (names are config.pack_member's: lists/<name>.yaml at most one folder down)
            (incoming / name).parent.mkdir(exist_ok=True)
            (incoming / name).write_bytes(data)
        target = folder() / version
        shutil.rmtree(target, ignore_errors=True)
        os.replace(incoming, target)
        config.write_text_atomic(folder() / "current.json",
                                 json.dumps({"version": version, "archive_sha256": digest}))
        for other in folder().iterdir():
            if other.is_dir() and other.name != version:
                shutil.rmtree(other, ignore_errors=True)
        log.info("List updates of %s are in use", manifest["date"])

    # ------------------------------------------------------------ in use
    def verify_active(self) -> None:
        """At the desk's start: a pack whose files changed on disk, that lost one, or that is older than the installed
        version (the person updated the plugin since) is removed. Never raises."""
        try:
            if not config.Profile.load().settings.data_updates:  # (off means off: this finishes a removal too)
                return self.remove()
            current = _read_json(folder() / "current.json")
            if not current:
                return
            version = current.get("version")
            if not isinstance(version, str) or not _VERSION.fullmatch(version):
                return self.remove()
            base = folder() / version
            manifest = _read_json(base / MANIFEST)
            files = manifest.get("files")
            if not manifest or not isinstance(files, dict):
                return self.remove()
            for name, digest in files.items():
                if not FILES(name) or not (base / name).is_file() or not hmac.compare_digest(
                        hashlib.sha256((base / name).read_bytes()).hexdigest(), str(digest)):
                    return self.remove()
            if updates.newer(config.plugin_version(), str(manifest.get("plugin"))):
                return self.remove()
        except Exception:
            return

    def remove(self) -> None:
        """The switch turned off (or a pack that doesn't check out): the pack is deleted, the shipped lists are used."""
        with contextlib.suppress(OSError):  # (first: a file that can't be deleted still leaves the pack unused)
            (folder() / "current.json").unlink(missing_ok=True)
        shutil.rmtree(folder(), ignore_errors=True)

    def state(self) -> dict[str, Any]:
        """The state's `data_pack`: whether it's on, and the pack in use's date and version (None: the lists that came
        with this version)."""
        try:
            on = config.Profile.load().settings.data_updates
        except Exception:
            on = config.DATA_UPDATES_DEFAULT
        manifest = _in_use() if on else None
        return {"on": on, "date": manifest.get("date") if manifest else None,
                "version": manifest.get("version") if manifest else None}


def _why(e: Exception) -> str:
    if isinstance(e, PackRefused):
        return str(e)
    return type(e).__name__


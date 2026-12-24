"""List updates between versions (design E1): the data files that change more often than the desk does, fetched from the
repository's own `data-pack` Release. A pack holds the files `config.pack_member` names: `desk_handled.yaml`, the
employer lists (`companies.yaml`, `lists/<name>.yaml`) and the towns (`places.yaml`), each checked against a strict
schema written below. Never the common questions (`question_bank.yaml`): a new or changed question needs a version.

Trust model:
1. The desk fetches only two fixed files of one Release (`data-pack`) of the repository its own installed `plugin.json`
   names, over https with TLS checked, following redirects only to https; nothing it is sent changes where it fetches
   from.
2. The `.sha256` file sits beside the archive on the same Release, so it proves only that the archive arrived whole and
   is the one published with it: it does not prove who published it. Whoever can change this repository's Releases
   (its owner, a stolen token, GitHub itself) can change both, exactly as for the Update button's installer.
3. What a pack can do is limited by the installed code, not by the pack: it is data only, checked against a strict
   schema written in code (and again at each start, check_files), and a pack that fails any check is thrown away whole
   while the shipped files stay in use.
4. A pack never goes backwards (older than the one in use, or built before the installed version) and never runs in
   practice mode, in the live check, in a copy run from the source code or while a job is being filled.
5. The person can turn it off in Settings, which deletes it and goes back to the lists that came with their version.

What a tampered pack could do: show or hide employers' openings under the "Only where the desk goes all the way" switch
and change the order jobs are queued in (desk.py's `usual_systems` and `likely_order` read `desk_handled.yaml`); add
employers (and lists) whose openings are searched on a job system's own shared domain where no password is ever typed (a
Greenhouse or Lever board anyone can open), so fake openings could appear in the list, which the desk fills, if the
person chose one and pressed Apply, as it does for any link they paste; add towns ("Within N miles"). It can never
change, move or remove anything the installed copy ships: an employer the installed lists name is in the pack exactly as
installed (every key, its values' types too, in its own file and its order), an installed town keeps its place. A new
employer is never named as an installed one, its aliases or related names (by the desk's own tests,
autofill._same_employer and _may_be_employer; plain ASCII only), nor as another new one; never on an installed
employer's own site, tenant or board, a host of a system with a saved password or a job board; it carries no aliases,
related names or mail domains (`password_for` and `PASSWORD_SITES` are code, and a site that isn't a job system's never
gets a password). A pack never adds a mail sender the desk takes a code from (`pipeline._employer_mail_domains` reads
only the installed lists), puts in a search anything its kind's searcher doesn't take whole (search.SEARCH_RULES), or
changes a rule of what the desk fills, presses, agrees to, ticks or submits (`never.py`, the common questions, notices,
cookie and account rules are code). An ID kept for an employer (the profile's employee_ids, an answer kept at one) never
goes to an employer only a pack names: it's asked (autofill.pack_added_employer). The person's own employers win over a
pack's new one of the same name (search._with_lists). Nothing in a pack is ever run, imported, formatted into a command
or used as a path.

The pack (format 1) is one ZIP_STORED file with `manifest.json` and the data files, built the same every time
(`pack_bytes`); `config.data_file`, `config.pack_lists` are what read a pack in use; the live check and practice by
environment (`JOB_APPLY_NEVER_SUBMIT=1`) read only the files that came with the plugin.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import functools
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
from urllib.parse import urlsplit

import httpx
import yaml

from . import config, updates

log = logging.getLogger("job_apply.datapack")

TAG = updates.DATA_TAG  # the dedicated Release's tag
ARCHIVE = updates.DATA_ARCHIVE
CHECKSUM = updates.DATA_CHECKSUM
FORMAT = 1
# the first version whose code reads this format and these files (raised by hand only when a schema changes)
MIN_PLUGIN = "0.4.24"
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
    """safe_load's, refusing any alias (an anchor with no alias expands nothing, so this alone stops a file that
    multiplies itself as it loads), any merge key (`<<`) and any key twice in one mapping (the last would win
    unseen)."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("aliases are refused")
        return super().compose_node(parent, index)

    def flatten_mapping(self, node: Any) -> None:
        if any(key.tag == "tag:yaml.org,2002:merge" for key, _ in node.value):
            raise yaml.YAMLError("merge keys are refused")
        super().flatten_mapping(node)

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        if isinstance(node, yaml.MappingNode):
            self.flatten_mapping(node)
            seen: list[Any] = []
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=True)
                if key in seen:
                    raise yaml.YAMLError("a key twice in one mapping")
                seen.append(key)
        return super().construct_mapping(node, deep=deep)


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
SITES_MAX = 200
NAMES_MAX = 20  # aliases, mail domains and related names an entry lists
LIST_KEYS = {"name", "careers_url", "ats", "confidence", "search", "no_search", "az_sites", "nv_sites", "aliases",
             "mail_domains", "related"}
LIST_REQUIRED = {"name", "careers_url", "ats", "confidence"}
NOTES = ("no_search", "az_sites", "nv_sites")  # an entry's words for people, never read as an address
OTHER_NAMES = ("aliases", "related", "mail_domains")
PLACES_MAX_STATES = 60
PLACES_MAX_TOWNS_A_STATE = 3000
PLACES_MAX_TOWNS = 5000
_BAD_SUFFIXES = (".local", ".internal", ".localhost", ".test", ".example", ".invalid", ".arpa")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# a search block's text, by its field kind (search.SEARCH_RULES says which field is which): nothing an address is made
# of where the text goes into a path or a query (no / unless named, no dot but a domain's, no ?, #, %, \, space)
_FIELD_TEXT = {
    "segment": re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}"),
    "words": re.compile(r"[A-Za-z][A-Za-z0-9 ,.'-]{0,99}"),
    "mcloud": re.compile(r"companies/[A-Za-z0-9-]{1,64}"),
    "digits": re.compile(r"[0-9]{1,20}"),
    "radius": re.compile(r"[0-9]{1,4}(?:km|mi)"),
    # (or Phenom's site for every country, Panera's, Dec 2026: from 0.4.60 on; an older version refuses such a pack,
    # and its shipped lists stay)
    "country": re.compile(r"[a-z]{2}|global"),
    "lang": re.compile(r"[a-z]{2}(?:_[a-z]{2})?"),
    "path": re.compile(r"/(?:[A-Za-z0-9_-]+/)*(?:[A-Za-z0-9_-]+)?"),
}
_DOTTED_WORD = re.compile(r"[A-Za-z0-9]\.[A-Za-z]")  # ("St. Louis" isn't one; "evil.com" is)
_URL_REFUSED = re.compile(r"[\s\\{}<>\"'`^|]|/\.\.?(?:[/?#]|$)|%(?:2e|2f|5c|00)", re.I)
_NOTE_REFUSED = re.compile(r"://|[/\\@{}<>]|www\.", re.I)
# hosts many employers share, each employer's board in the address's path: a new employer may name these though the
# installed lists do (another installed host is that employer's own; search.SEARCH_RULES' fixed hosts are shared too)
SHARED_HOSTS = frozenset({"boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co",
                          "careers.smartrecruiters.com", "jobs.smartrecruiters.com", "jobs.jobvite.com",
                          "www.paycomonline.net"})
WINDOWS_DEVICES = re.compile(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", re.I)
# a new employer's name: plain letters, digits and the marks the installed names use ("&", ".", ",", "'", "-", brackets)
NEW_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 &.,'()-]*[A-Za-z0-9.)])?")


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


def _url_host(value: Any, *, query: bool = False) -> str:
    """The host of an https address: no user name, port, backslash, space, brace (but `{query}` where `query`), dot
    segment or encoded slash or dot; a host that is plainly a host name."""
    text = _text(value, 1, URL_MAX, "an address")
    if query:
        text = text.replace("{query}", "")
    if not text.startswith("https://"):
        raise PackRefused("an address that isn't https")
    if _URL_REFUSED.search(text):
        raise PackRefused("an address with a brace, a backslash, a space or a dot segment")
    authority = re.split(r"[/?#]", text[len("https://"):], maxsplit=1)[0]
    if "@" in authority or ":" in authority:
        raise PackRefused("an address with a user name or a port")
    return _check_public(authority)


def _check_public(host: str) -> str:
    """A public host name: written as one (lower case), never an IP address or a local name."""
    if not _HOST.fullmatch(host) or len(host) > 253:
        raise PackRefused("an address whose host isn't a host name")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise PackRefused("an IP address")
    if host.endswith(_BAD_SUFFIXES) or host.rsplit(".", 1)[-1].isdigit():
        raise PackRefused("a host that isn't a public name")
    return host


def _field(kind: str, value: Any, rule: Any) -> set[str]:
    """One field of a search block checked as its kind; the hosts it makes the searcher ask."""
    from .autofill import US_STATES

    if kind in ("url", "query_url"):
        return {_url_host(value, query=kind == "query_url")}
    if kind == "host":
        return {_check_public(_text(value, 1, 253, "a search's host"))}
    if kind == "label":
        if not isinstance(value, str) or not _LABEL.fullmatch(value):
            raise PackRefused("a search's host label isn't one")
        return {_check_public(f"{value}.{rule.label_domain}")}
    if kind == "domain":
        _check_public(_text(value, 1, 253, "a search's domain"))
        return set()
    if kind == "whole":
        _whole(value, 0, 10**12, "a search's number")
    elif kind == "number":
        _number(value, -180, 180, "a search's number")
    elif kind == "state":
        if value not in US_STATES:
            raise PackRefused("a search's state isn't one")
    elif kind == "states":
        if not isinstance(value, dict) or not 1 <= len(value) <= PLACES_MAX_STATES:
            raise PackRefused("a search's states aren't a short mapping")
        for state, number in value.items():
            if state not in US_STATES:
                raise PackRefused("a search's state isn't one")
            _whole(number, 0, 10**12, "a search's number")
    elif kind in _FIELD_TEXT:
        if not isinstance(value, str) or not _FIELD_TEXT[kind].fullmatch(value) or ".." in value:
            raise PackRefused(f"a search's {kind} isn't plain")
        if kind == "words" and _DOTTED_WORD.search(value):
            raise PackRefused("a search's words hold a host")
    else:
        raise PackRefused("a search's field of a kind this version doesn't check")
    return set()


def _check_block(kind: Any, block: Any) -> set[str]:
    """A search block as search.SEARCH_RULES says its kind reads it (a kind or a field it doesn't name refuses it); the
    hosts the searcher asks."""
    from .search import SEARCH_RULES

    rule = SEARCH_RULES.get(kind) if isinstance(kind, str) else None
    if rule is None:
        raise PackRefused("a search of a kind this version doesn't have")
    hosts = set(rule.hosts)
    if isinstance(block, str) and rule.text:
        hosts |= _field(rule.text, block, rule)
    elif isinstance(block, list) and rule.many:
        if not 1 <= len(block) <= SEARCH_ITEMS_MAX:
            raise PackRefused("a search's list is the wrong length")
        for item in block:
            hosts |= _field(rule.many, item, rule)
    elif isinstance(block, dict) and rule.fields:
        kinds = dict(rule.fields)
        _mapping(block, set(kinds), "a search")
        if not rule.required <= set(block):
            raise PackRefused("a search lacks a field its kind needs")
        for name, value in block.items():
            hosts |= _field(kinds[name], value, rule)
    else:
        raise PackRefused("a search isn't in a shape its kind takes")
    return hosts


def _search_of(entry: dict[str, Any]) -> tuple[str | None, set[str]]:
    """An entry's search kind (None for none) and the hosts its searcher asks."""
    if "search" not in entry:
        return None, set()
    search = entry["search"]
    if not isinstance(search, dict) or len(search) != 1:
        raise PackRefused("a search must name exactly one kind")
    kind = next(iter(search))
    return kind, _check_block(kind, search[kind])


def _boards(entry: dict[str, Any]) -> set[tuple[str, str]]:
    """What tells an employer's board apart where many employers share one host: its system and token (a Greenhouse
    board's, a Lever, SmartRecruiters or Jobvite company's, a Paycom portal's, a NEOGOV agency's, an Eightfold domain),
    from its search and from any address on such a host (the path's first part; Paycom's, its portal)."""
    from . import ats

    out: set[tuple[str, str]] = set()
    search = entry.get("search")
    if isinstance(search, dict) and len(search) == 1:
        kind, block = next(iter(search.items()))
        if kind in ("greenhouse", "lever", "smartrecruiters", "jobvite", "paycom", "neogov") and isinstance(block, str):
            out.add((kind, block.strip("/").lower()))
        elif kind == "neogov" and isinstance(block, dict) and isinstance(block.get("agency"), str):
            out.add((kind, block["agency"].strip("/").lower()))
        elif kind == "eightfold" and isinstance(block, dict) and isinstance(block.get("domain"), str):
            out.add((kind, block["domain"].lower()))
    for url in _strings([entry.get("careers_url"), search]):
        parts = urlsplit(url) if url.startswith("https://") else None
        if parts is None or (parts.hostname or "") not in SHARED_HOSTS:
            continue
        path = [p for p in parts.path.lower().split("/") if p]
        if "portal" in path and path.index("portal") + 1 < len(path):  # (Paycom: /v4/ats/web.php/portal/<id>/...)
            path = path[path.index("portal") + 1:]
        if path:
            out.add((ats.shared_system(url) or "", path[0]))
    return out


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


class _Installed:
    """One employer of the installed lists (read from the plugin's own data folder, never from the pack)."""

    def __init__(self, entry: dict[str, Any]) -> None:
        self.entry = entry
        self.kind, searched = _search_of(entry)
        self.hosts = searched | {_url_host(entry.get("careers_url"))}
        self.boards = _boards(entry)
        self.names = [str(entry.get("name") or "")] + [str(a) for key in ("aliases", "related")
                                                        for a in entry.get(key) or [] if isinstance(a, str)]


class _Reference:
    """What the installed copy ships (read from its own data folder, never from the pack): each list file's employers by
    autofill.norm of their names, in order, and what every installed employer names (hosts, boards, names), and the
    installed towns."""

    def __init__(self) -> None:
        self._files: dict[str, dict[str, _Installed]] | None = None

    def _read(self, path: Path) -> Any:
        try:
            return config.read_yaml(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            raise PackRefused("the installed data can't be read") from e

    @property
    def files(self) -> dict[str, dict[str, _Installed]]:
        """Each installed list file (companies.yaml, lists/<name>.yaml) to its employers, by norm of their names."""
        if self._files is None:
            from .autofill import norm

            data = config.PLUGIN_ROOT / "data"
            names = ["companies.yaml", *(f"lists/{p.name}" for p in sorted((data / "lists").glob("*.yaml")))]
            files: dict[str, dict[str, _Installed]] = {}
            for name in names:
                entries = self._read(data / name).get("companies") or []
                files[name] = {norm(c.get("name")): _Installed(c) for c in entries if isinstance(c, dict)}
            self._files = files
        return self._files

    @functools.cached_property
    def employers(self) -> dict[str, _Installed]:
        return {key: e for entries in self.files.values() for key, e in entries.items()}

    @functools.cached_property
    def hosts(self) -> set[str]:
        """Every host the installed lists' addresses name and their searchers ask."""
        return {h for e in self.employers.values() for h in e.hosts}

    @functools.cached_property
    def boards(self) -> set[tuple[str, str]]:
        return {b for e in self.employers.values() for b in e.boards}

    @functools.cached_property
    def names(self) -> list[str]:
        """Every installed employer's name, aliases and related names."""
        return [n for e in self.employers.values() for n in e.names]

    @functools.cached_property
    def towns(self) -> dict[str, Any]:
        return self._read(config.PLUGIN_ROOT / "data" / "places.yaml")


def _same(a: Any, b: Any) -> bool:
    """Equal and of the same types all the way down: never by Python's == alone (35300.0, True and "35300" aren't an
    installed 35300)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return bool(a == b)


def _same_or_may_be(a: str, b: str) -> bool:
    """The desk's own tests of two employers' names (autofill: the same employer, or one that may be it)."""
    from .autofill import _may_be_employer, _same_employer

    return _same_employer(a, b) or _may_be_employer(a, b)


def _check_note(entry: dict[str, Any], key: str) -> None:
    """no_search, az_sites, nv_sites of a new employer: words for people, naming no address."""
    if key not in entry:
        return
    value = _text(entry[key], 1, SEARCH_TEXT_MAX if key == "no_search" else SITES_MAX, f"an employer's {key}")
    if _NOTE_REFUSED.search(value) or _DOTTED_WORD.search(value):
        raise PackRefused(f"an employer's {key} names an address")


def _check_host_for_new(host: str, reference: _Reference) -> None:
    """A new employer's host: a job system's own shared domain where the desk never types a saved password (and not a
    job board's), never a host an installed employer names as its own."""
    from . import ats, pipeline
    from .search import SEARCH_RULES

    url = f"https://{host}/"
    system = ats.shared_system(url)
    if system is None or system in ats.JOB_BOARDS or pipeline.password_for(url) is not None:
        raise PackRefused("a new employer on a site that isn't a job system's shared one without a password")
    shared = SHARED_HOSTS | {h for rule in SEARCH_RULES.values() for h in rule.hosts}
    if host in reference.hosts and host not in shared:
        raise PackRefused("a new employer on an installed employer's own site")


def _check_new(entry: Any, reference: _Reference) -> str:
    """An employer the installed lists don't name; its name."""
    from . import ats

    entry = _mapping(entry, LIST_KEYS - set(OTHER_NAMES), "a new employer")
    if not LIST_REQUIRED <= set(entry):
        raise PackRefused("an employer lacks a name, address, system or confidence")
    who = _text(entry["name"], NAME_MIN, NAME_MAX, "an employer's name").strip()
    if not NEW_NAME.fullmatch(who) or sum(c.isalpha() for c in who) < NAME_MIN:
        raise PackRefused("a new employer's name isn't plain letters, digits and a few marks")
    if any(_same_or_may_be(who, name) for name in reference.names):
        raise PackRefused("a new employer named as an installed one")
    hosts = {_url_host(entry["careers_url"])}
    if not isinstance(entry["ats"], str) or entry["ats"] not in set(ats.ATS_NAMES) | {"custom", "unknown"}:
        raise PackRefused("an employer's job system is unknown")
    if entry["confidence"] not in ("high", "medium", "low"):
        raise PackRefused("an employer's confidence is unknown")
    if ("search" in entry) == ("no_search" in entry):
        raise PackRefused("an employer needs a search or why there is none, never both")
    hosts |= _search_of(entry)[1]
    for note in NOTES:
        _check_note(entry, note)
    for host in sorted(hosts):
        _check_host_for_new(host, reference)
    if entry["ats"] != ats.shared_system(entry["careers_url"]):
        raise PackRefused("a new employer's job system isn't its address's")
    if _boards(entry) & reference.boards:
        raise PackRefused("a new employer on an installed employer's board")
    return who


def _check_companies(name: str, data: bytes, reference: _Reference) -> list[str]:
    """A list file: every employer the installed file of that name has, exactly as installed and in its order, and new
    ones; the new ones' names."""
    from .autofill import norm

    if name.startswith("lists/") and WINDOWS_DEVICES.fullmatch(name[len("lists/"):-len(".yaml")]):
        raise PackRefused("a list named as a Windows device")
    top = _load_yaml(data, name)
    if not isinstance(top, dict) or set(top) != {"companies"}:
        raise PackRefused(f"{name} has other keys")
    entries = top["companies"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= LIST_MAX_ENTRIES:
        raise PackRefused(f"{name}'s employers are the wrong number")
    installed = reference.files.get(name, {})
    kept: list[str] = []
    new: list[str] = []
    for entry in entries:
        key = norm(entry.get("name")) if isinstance(entry, dict) and isinstance(entry.get("name"), str) else ""
        if key in installed:
            if not _same(entry, installed[key].entry):
                raise PackRefused("an installed employer changed")
            kept.append(key)
        elif key in reference.employers:
            raise PackRefused("an installed employer in another list than its own")
        else:
            new.append(_check_new(entry, reference))
    if kept != list(installed):
        raise PackRefused("a list that leaves out, repeats or reorders an installed employer")
    return new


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
    for state, entry in reference.towns.items():  # (the installed towns stay as they are: a pack only adds)
        have = top.get(state)
        if not isinstance(have, dict):
            raise PackRefused("places.yaml leaves out an installed state")
        towns, mine = entry.get("towns") or {}, have["towns"]
        if any(not _same(mine.get(t), at) for t, at in towns.items()):
            raise PackRefused("an installed town moved or went")
        installed_keys = {norm(t) for t in towns}
        if any(norm(t) in installed_keys and t not in towns for t in mine):
            raise PackRefused("an installed town written another way")
        needs = {norm(t) for t in entry.get("needs_state") or []}
        given = {norm(t) for t in have.get("needs_state") or []}
        if given & installed_keys != needs:
            raise PackRefused("an installed town's needs_state changed")


def check_files(files: dict[str, bytes]) -> None:
    """Every data file of a pack against its schema and the installed data (PackRefused, or nothing): what a pack is
    checked by as it arrives (validate) and again at each start (DataPack.verify_active)."""
    reference = _Reference()
    new: list[str] = []
    for name, data in files.items():
        if not FILES(name):
            raise PackRefused("a member with a name that isn't expected")
        if name == "desk_handled.yaml":
            _check_handled(data)
        elif name == "places.yaml":
            _check_places(data, reference)
        else:  # (companies.yaml, lists/<name>.yaml: pack_member allows nothing else)
            new += _check_companies(name, data, reference)
    for i, who in enumerate(new):  # (no two new employers one, by the desk's own test: in a list or across lists)
        if any(_same_or_may_be(who, other) for other in new[i + 1:]):
            raise PackRefused("two new employers named as one")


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
    check_files(files)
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
        _places_look_again()
        log.info("List updates of %s are in use", manifest["date"])

    # ------------------------------------------------------------ in use
    def verify_active(self) -> None:
        """At the desk's start: a pack whose files changed on disk, that lost one, that is older than the installed
        version (the person updated the plugin since) or that this version's schemas and installed lists refuse
        (check_files) is removed. Never raises."""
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
            held: dict[str, bytes] = {}
            for name, digest in files.items():
                if not FILES(name) or not (base / name).is_file():
                    return self.remove()
                held[name] = (base / name).read_bytes()
                if not hmac.compare_digest(hashlib.sha256(held[name]).hexdigest(), str(digest)):
                    return self.remove()
            if updates.newer(config.plugin_version(), str(manifest.get("plugin"))):
                return self.remove()
            check_files(held)  # (again, by this version's schemas and installed lists: a pack an older one took goes)
        except PackRefused:
            return self.remove()
        except Exception:
            return

    def remove(self) -> None:
        """The switch turned off (or a pack that doesn't check out): the pack is deleted, the shipped lists are used."""
        with contextlib.suppress(OSError):  # (first: a file that can't be deleted still leaves the pack unused)
            (folder() / "current.json").unlink(missing_ok=True)
        shutil.rmtree(folder(), ignore_errors=True)
        _places_look_again()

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


def _places_look_again() -> None:
    """The towns are read from the file now in use at the next lookup (places.py trusts its last look for a moment)."""
    from . import places  # (places reads search, which this module's checks read)

    places.forget()


def _why(e: Exception) -> str:
    if isinstance(e, PackRefused):
        return str(e)
    return type(e).__name__


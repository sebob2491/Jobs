"""List updates between versions (design E1a): the data files that change more often than the desk does, fetched
from the repository's own `data-pack` Release. In this version the pack holds one file, `desk_handled.yaml`.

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

What a tampered `desk_handled.yaml` could do: change which openings show under the "Only where the desk goes all the
way" switch, each opening's "handled" mark, and through it the order jobs are queued in (desk.py's `usual_systems` and
`likely_order` read the list). It can never change what the desk fills, presses, agrees to or submits, nor where a
password goes.

The pack (format 1) is one ZIP_STORED file with `manifest.json` and the data files, built the same every time
(`pack_bytes`); `config.data_file` is what reads a pack in use.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import hmac
import io
import json
import logging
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
MIN_PLUGIN = "0.4.18"
FILES = config.PACK_FILES  # the data files a pack may hold (E1b adds to this)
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
    members += [_member(name, files[name]) for name in FILES if name in files]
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


_SCHEMAS: dict[str, Callable[[bytes], None]] = {"desk_handled.yaml": _check_handled}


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
            if info.filename != MANIFEST and info.filename not in FILES:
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
    for name, data in files.items():
        _SCHEMAS[name](data)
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
    if not isinstance(files, dict) or not set(files) <= set(FILES):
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
    """The manifest of the pack config.data_file would use (for any of FILES), or None."""
    path = config.data_file(FILES[0])
    if path == config.PLUGIN_ROOT / "data" / FILES[0]:
        return None
    manifest = _read_json(path.parent / MANIFEST)
    return manifest or None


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
        for name, data in files.items():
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
                if name not in FILES or not (base / name).is_file() or not hmac.compare_digest(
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


"""A server that answers "too many requests": how long its other jobs are left alone (pipeline.Applier holds them by
it). After the first such answer HOLDS[0]; one job's try after it that meets it again HOLDS[1], then HOLDS[2]; after
that no try by itself, the person's press only, for LAPSES. A page that loads normally ends it. Kept over a restart in
FILE."""
from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from . import config

FILE = "limited-sites.json"
HOLDS = (30 * 60, 2 * 3600, 6 * 3600)
FORGOTTEN = 24 * 3600  # a hold ended this long ago says nothing of the next answer
LAPSES = 7 * 24 * 3600  # the last step, which nothing ends by itself, is forgotten this long after that answer
READ_MOST = 64 * 1024
KEPT_MOST = 100
# Workday's tenants share numbered servers, and two of them met the limit 75 seconds apart on one real desk: the
# server is what is held. Any other system, its exact host.
_WORKDAY = re.compile(r"(?:^|\.)(wd\d+)\.(?:myworkdayjobs|myworkdaysite)\.com$")


def server_of(url: str) -> str:
    try:
        host = (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""
    m = _WORKDAY.search(host)
    return f"{m.group(1)} (Workday)" if m else host


class Limits:
    """The servers held: for each, `step` (which of HOLDS; len(HOLDS): the person's), `at` (when it last answered so)
    and `until` (when one job may try; 0 for none by itself). `path`: where it's kept, None for a desk that keeps
    nothing."""

    def __init__(self, path: Callable[[], Path | None]):
        self._path = path
        self._kept: dict[str, dict[str, float]] | None = None
        self._unsaved = False  # (the last write failed: what's held here is all there is)

    def _all(self) -> dict[str, dict[str, float]]:
        if self._kept is None:
            path = self._path()
            if path is None:
                return {}  # (not kept, or not yet: read once it is)
            self._kept = _read(path)
        return self._kept

    def reread(self) -> None:
        """Read the file again at the next look: another desk may have written it."""
        if self._path() is not None and not self._unsaved:
            self._kept = None

    def none(self) -> bool:
        return not self._all()

    def get(self, server: str) -> dict[str, float] | None:
        entry = self._all().get(server)
        if entry:
            if not _sound(entry):  # (the clock was set back since: it would hold for as long as that)
                del self._all()[server]
                return None
            entry["until"] = min(entry["until"], time.time() + HOLDS[-1])
        if entry and (time.time() - entry["at"] > LAPSES if entry["step"] >= len(HOLDS)
                      else time.time() - entry["until"] > FORGOTTEN):
            return None
        return entry

    def active(self, server: str) -> bool:
        """Is no job to try it by itself just now?"""
        entry = self.get(server)
        return entry is not None and (entry["step"] >= len(HOLDS) or time.time() < entry["until"])

    def met(self, server: str, began: float) -> None:
        """A pass that began at `began` was answered "too many requests"."""
        self.reread()
        entry, now = self.get(server), time.time()
        if entry and began < entry["at"]:
            return  # (under way as it was first said: the same answer, not another try)
        step = 0 if not entry else int(entry["step"])
        if entry and entry["until"] <= began:  # (the try after a hold; one the person pressed during it steps none)
            step = min(step + 1, len(HOLDS))
        until = now + HOLDS[step] if step < len(HOLDS) else 0.0
        self._keep(server, {"step": step, "at": now, "until": until})

    def loaded(self, server: str, began: float) -> bool:
        """A pass that began at `began` got a normal page there: held no longer (True when it was)."""
        self.reread()
        entry = self.get(server)
        if not entry or began < entry["at"]:
            return False
        self._keep(server, None)
        return True

    def _keep(self, server: str, entry: dict[str, float] | None) -> None:
        path = self._path()
        kept = self._all() if path is not None or self._kept is not None else {}
        self._kept = kept
        kept.pop(server, None)
        if entry:
            kept[server] = entry
        while len(kept) > KEPT_MOST:
            kept.pop(next(iter(kept)))
        if path is None:
            return
        try:
            config.write_text_atomic(path, json.dumps(kept))
            self._unsaved = False
        except OSError:
            self._unsaved = True
            logging.getLogger(__name__).warning("couldn't keep which servers are left alone", exc_info=True)


def _sound(entry: dict[str, float]) -> bool:
    """Numbers, and said no later than now (a minute's drift aside)."""
    return (math.isfinite(entry["at"]) and math.isfinite(entry["until"]) and entry["at"] <= time.time() + 60)


def _read(path: Path) -> dict[str, dict[str, float]]:
    """What was kept; nothing where it can't be read or isn't what was written."""
    try:
        with path.open(encoding="utf-8") as f:
            text = f.read(READ_MOST + 1)
        if len(text) > READ_MOST:
            return {}
        kept = json.loads(text)
        most = time.time() + HOLDS[-1]
        return {str(k): {"step": min(max(int(v["step"]), 0), len(HOLDS)), "at": float(v["at"]),
                         "until": min(float(v["until"]), most)} for k, v in list(kept.items())[:KEPT_MOST]
                if _sound({"at": float(v["at"]), "until": float(v["until"])})}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return {}

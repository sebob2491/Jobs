"""Where a pass at a job spends its time, in seconds: a tally for the job's history line and the live check's record.

Numbers only, never a word of a page. Each job's pass runs in a task of its own, so what is timed finds that pass's
tally in a context variable; with none there (Claude's own tools, a test of one part) nothing is counted. A part
timed inside another takes its own time out of the outer one (a press waits on the site, the settling inside it is
settling), so the parts never add up to more than the pass, unless two run at once.

The parts: open (opening the job's page), answer (waiting on the site after a press or a page load), settle (waiting
for a page to stop drawing), fill (putting in the answers), list (reading and picking from dropdowns), inbox (held
while another job has the inbox), turn (held while another job is on the same site), save (keeping the page a pass
stopped on)."""

from __future__ import annotations

import contextlib
import functools
import time
from collections.abc import Callable, Coroutine, Iterator
from contextvars import ContextVar
from typing import Any, ParamSpec, TypeVar

PARTS = ("open", "answer", "settle", "fill", "list", "inbox", "turn", "save")

_P = ParamSpec("_P")
_R = TypeVar("_R")


class Tally:
    """One pass's seconds by part, and how many of its presses waited out the whole wait for a new tab."""

    def __init__(self) -> None:
        self.began = time.monotonic()
        self.seconds = dict.fromkeys(PARTS, 0.0)
        self.new_tab_waits = 0

    def said(self) -> dict[str, float | int]:
        """As the history keeps it: the whole pass ("all") and each part that took any time, to a tenth of a second,
        and "newtab", the presses that waited the whole wait for a new tab."""
        out: dict[str, float | int] = {"all": round(time.monotonic() - self.began, 1)}
        out.update({part: round(s, 1) for part, s in self.seconds.items() if round(s, 1) > 0})
        if self.new_tab_waits:
            out["newtab"] = self.new_tab_waits
        return out


# the pass's tally, and the seconds of the parts timed inside the one now being timed
_now: ContextVar[tuple[Tally, list[float]] | None] = ContextVar("job_apply_tally", default=None)


def begin() -> Tally:
    """A new tally for the task this is called in, and what it starts from here on."""
    tally = Tally()
    _now.set((tally, [0.0]))
    return tally


@contextlib.contextmanager
def part(name: str) -> Iterator[None]:
    """The time inside counts as `name`'s, less what parts timed inside it take."""
    frame = _now.get()
    if frame is None:
        yield
        return
    tally, outer = frame
    inner = [0.0]
    token = _now.set((tally, inner))
    began = time.monotonic()
    try:
        yield
    finally:
        _now.reset(token)
        took = time.monotonic() - began
        tally.seconds[name] += max(took - inner[0], 0.0)
        outer[0] += took


def timed(name: str) -> Callable[[Callable[_P, Coroutine[Any, Any, _R]]], Callable[_P, Coroutine[Any, Any, _R]]]:
    """A coroutine whose time counts as `name`'s."""
    def wrap(fn: Callable[_P, Coroutine[Any, Any, _R]]) -> Callable[_P, Coroutine[Any, Any, _R]]:
        @functools.wraps(fn)
        async def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            with part(name):
                return await fn(*args, **kwargs)
        return run
    return wrap


def new_tab_waited() -> None:
    """A press waited the whole wait for a new tab, and none came."""
    frame: Any = _now.get()
    if frame is not None:
        frame[0].new_tab_waits += 1

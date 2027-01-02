"""The link from Claude to a Job Desk running in another process (the Start menu's, or another Claude session's), so
there is one desk whoever opened it: Claude's tools that have no desk of their own hand their calls to that one, and
open_job_desk opens its window rather than starting a second desk over the same folder, queue and browser.

A running desk keeps its port and a second key, the link's, in its watch file (watch_path). That key is good for what
this module asks and nothing else (desk.Desk._allowed: is there a desk, the tools named in LINKED, the wait for mail
requests, open your own window): nothing here changes a setting, shows a password, quits the desk or submits. The page's
own key, which does all of that, is in no file. A desk from before 0.4.106 has the page's key in its file (page_key), so
no key ever leaves this module for anything Claude reads: not in an answer, an error, a log or a repr. The link speaks
to 127.0.0.1 alone, with no proxy and no redirect.

What this can't keep from a program run as the person: the window it opens is a browser started with a one-time code on
its command line (window.py), which whoever reads that line first, within its minute, could trade for the page."""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import http.client
import json
import os
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator
from email.message import Message
from pathlib import Path
from typing import IO, Any

from . import config

# The tools of server.py a running desk will run for another process, by name (desk.Desk.claude_view). No other.
LINKED = frozenset({
    "desk_apply",
    "desk_jobs",
    "mail_requests",
    "give_mail",
    "indeed_requests",
    "give_indeed",
})
MOST_BYTES = 2 * 1024 * 1024  # the largest call the desk reads
TOO_MUCH = "That is too much to hand the Job Desk at once."
SAFETY_SECONDS = 5  # how long a desk is given to say it's there (at)
ANSWER_SECONDS = 20  # how long a call waits for the desk's answer
# and the tools that are given longer (give_mail: the desk itself waits pipeline.GIVE_MAIL_WAIT for its answer;
# desk_apply: it reads postings for hand_over.READING_SECONDS)
SLOW_ANSWERS = {"give_mail": 60, "desk_apply": 120}
OLDER = ("The Job Desk that's open is an older version. Press Update now in its Settings, under Updates and about. "
         "If it was opened from Claude, restart the Claude app.")
# what a tool that would start the desk's browser in this process says while that desk has it (browser_taken)
TAKEN = "The Job Desk is open and has the browser. Hand it the job with desk_apply, or quit the desk first."


START_FILE = "desk_starting.json"  # which process is starting a desk over this folder now (Turn)
START_WAIT = 30  # seconds a start waits on one that runs and doesn't finish, before it starts beside it
START_LOOK = 0.25  # seconds between its looks
NO_FILE_WAIT = 3  # and seconds a folder that takes no such file at all holds a start up
_clock = time.monotonic  # (the tests move it)


class LinkError(Exception):
    """Why the running desk didn't do what was asked, in words for the person: never with its key or address."""


class DeskGone(LinkError):
    """No desk answered as one: it has ended, or something else is on its port."""


# How long the watch may run in the background, in milliseconds: the most the Bash tool of Claude Code takes as its
# `timeout`, whose own default would end the watch (or a later, longer one) before the watch ends by itself
WATCH_TIMEOUT_MS = 7_200_000


def watch_path(port: int) -> Path:
    """Where a running desk keeps its port and the link's key, for this link and Claude's watch of its mail requests
    (job-apply-wait-mail): the person's alone to read, and gone as the desk stops. Never on a command line, where other
    programs see it."""
    return config.home() / f"desk_watch_{port}.json"


def watch_command(port: int) -> str:
    """The command Claude runs in the background to wait for the mail requests of the desk on `port`: the same in Git
    Bash, PowerShell and a Unix shell, and with no key in it (the watch reads that desk's watch file). The server folder
    is this process's own: the one Claude's uv runs."""
    server = (config.PLUGIN_ROOT / "server").as_posix()
    return f'uv run --quiet --frozen --project "{server}" job-apply-wait-mail --desk "{watch_path(port).as_posix()}"'


def how_to_see_it() -> str:
    """What to say of a desk that was asked for its window and opened none (it runs where no browser is found, as
    Claude's process can): asking it again never would, and nor would its shortcut, which asks the same desk. The whole
    command, as the plugin's copy has no shortcut and by then Claude, which could tell them, is closed."""
    server = (config.PLUGIN_ROOT / "server").as_posix()
    return ("It couldn't open its window. If there is none to be found, close the Claude that opened it (or quit that "
            "desk), then open it from its Start menu shortcut, if there is one, or run this in a terminal: "
            f'uv run --project "{server}" job-apply-desk')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """An answer that sends the call elsewhere is no answer: the key goes to the port it was meant for and nowhere."""

    def redirect_request(self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str,
                         headers: Message, newurl: str) -> None:
        return None


def straight_opener() -> urllib.request.OpenerDirector:
    """How the desk on this computer is asked: straight (127.0.0.1 is never behind a proxy), and never onwards."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _let_it_in_front() -> None:
    """Windows lets a window come to the front only from the program the person is at, or one that program allows: the
    desk, asked from a start the person just made, is a program in the background, and its window would open behind the
    others. Where Windows refuses this (Claude's own process asking), the window may."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError, AttributeError):
            # (ASFW_ANY: any program, until the person's next press)
            ctypes.WinDLL("user32").AllowSetForegroundWindow(ctypes.c_ulong(0xFFFFFFFF))


class Link:
    """A running desk, by its port and the key in its watch file. `busy`: it took the connection and didn't answer in
    time (at). `page_key`: that key is the page's own, as in the file of a desk from before 0.4.106."""

    __slots__ = ("_token", "busy", "page_key", "port")

    def __init__(self, port: int, token: str, busy: bool = False, page_key: bool = False) -> None:
        self.port = port
        self.busy = busy
        self.page_key = page_key
        self._token = token

    def __repr__(self) -> str:
        return f"Link(port={self.port})"

    def page_address(self) -> str | None:
        """An older desk's page with its key in it (page_key), or None for any other, whose page's key is its own: for
        the person's own second start (desk_open), never for Claude."""
        return f"http://127.0.0.1:{self.port}/?t={self._token}" if self.page_key else None

    def open_window(self) -> bool:
        """Have the desk open its own window (or tab: settings.desk_window), and say whether it did. An older desk can't
        be asked that: its window is opened from here, with the one-time code it gives (desk_open.window_address)."""
        if (url := self.page_address()) is not None:
            from . import desk_open, window

            coded = desk_open.window_address(url)
            return coded is not None and bool(window.open_window(coded, desk_open._desk_window()))
        _let_it_in_front()
        try:
            said = self._ask(b"", ANSWER_SECONDS, path="/api/window/open")
        except LinkError:
            return False
        return isinstance(said, dict) and said.get("opened") is True

    def call(self, tool: str, args: dict[str, Any]) -> Any:
        """What the desk's `tool` answered when run with `args` in the desk's own process."""
        data = json.dumps({"tool": tool, "args": args}).encode("utf-8")
        if len(data) > MOST_BYTES:  # (said here: the desk may cut so long a call off before its answer is read)
            raise LinkError(TOO_MUCH)
        return self._ask(data, SLOW_ANSWERS.get(tool, ANSWER_SECONDS))

    def about(self, linked: bool = False) -> dict[str, Any]:
        """What the desk says of itself (Desk.claude_view's GET): `emailed_codes`, should Claude watch for its mail
        requests (Desk.mail_watch), with the watch command built from this process's server folder; `browser`, has it
        its browser open or a job going; `never_submit`, is it in practice mode by its own environment. With `linked`,
        the desk takes it that Claude is at work with it (open_job_desk), and not only a browser tool asking."""
        said = self._ask(None, ANSWER_SECONDS, "?linked=1" if linked else "")
        if not isinstance(said, dict):
            return {}
        if isinstance(codes := said.get("emailed_codes"), dict):
            codes.update(watch_command=watch_command(self.port), watch_timeout_ms=WATCH_TIMEOUT_MS)
        return said

    def _ask(self, data: bytes | None, seconds: float, query: str = "", path: str = "/api/claude") -> Any:
        """`path` (the tools' route, unless said), asked (with `data`: a POST) and read. Every failure is a LinkError in
        words of this module's or the desk's own: an exception's words are never passed on, as one can quote the header
        that holds the key."""
        late = (f"The Job Desk didn't answer in {seconds:g} seconds. It may still be doing it: look at its page "
                "before trying again.")
        gone = "The Job Desk stopped answering. Open it again with open_job_desk()."
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}{query}", data=data,
                                             headers={"x-desk-token": self._token, "content-type": "application/json"})
            opener = straight_opener()
            with opener.open(request, timeout=seconds) as answer:
                return json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:  # (the route itself, or a tool it doesn't know yet)
                raise LinkError(OLDER) from None
            said = None
            with contextlib.suppress(OSError, ValueError, AttributeError, http.client.HTTPException):
                said = json.loads(e.read().decode("utf-8")).get("error")
            if isinstance(said, str) and e.code != 403:
                raise LinkError(said) from None
            raise DeskGone(gone) from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise LinkError(late) from None
            raise DeskGone(gone) from None
        except TimeoutError:
            raise LinkError(late) from None
        except (OSError, ValueError, http.client.HTTPException):
            raise DeskGone(gone) from None


def _ended(pid: Any) -> bool:
    """Is the process `pid` gone, for certain? A desk that was killed, or that the computer was shut down on, leaves its
    watch file, and another program may have its port by then. (Never os.kill on Windows, which ends the process.)"""
    if type(pid) is not int or pid <= 0:
        return False
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE: to ask whether it has ended, no more
        if not handle:
            return ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER: there is no such process
        try:
            return kernel.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0: it has ended
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):  # (another person's process, say: there is one)
        return False
    return False


def at(port: int, other_process: bool = False) -> Link | None:
    """The desk running on `port`, or None: its watch file's key, as the desk answering there takes it (asked
    /api/safety, whose answer another program's wouldn't be). One that takes the connection and doesn't answer in time
    is a desk too busy to, not none (`busy`): a second one beside it would fill from the same queue. A desk whose
    process has ended is none, whatever has its port now. With `other_process`, a desk of this very process doesn't
    count."""
    try:
        said = json.loads(watch_path(port).read_text(encoding="utf-8"))
        token = said["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(token, str) or not token or said.get("port") != port:
        return None
    if (other_process and said.get("pid") == os.getpid()) or _ended(said.get("pid")):
        return None
    page_key = said.get("page_key") is not False  # (a file that doesn't say is an older desk's)
    try:
        ask = urllib.request.Request(f"http://127.0.0.1:{port}/api/safety", headers={"x-desk-token": token})
        opener = straight_opener()
        with opener.open(ask, timeout=SAFETY_SECONDS) as answer:
            lines = json.loads(answer.read(MOST_BYTES).decode("utf-8")) if answer.status == 200 else None
            if not isinstance(lines, dict) or not isinstance(lines.get("lines"), list):
                return None
    except TimeoutError:  # (a connection that couldn't be made in time is a URLError: nothing there)
        return Link(port, token, busy=True, page_key=page_key)
    except (OSError, ValueError, http.client.HTTPException):
        return None  # nothing on the port (a desk that ended without tidying up), or something else there
    return Link(port, token, page_key=page_key)


def find() -> Link | None:
    """This folder's running desk in another process, or None: the watch files, newest first, each asked. One that
    answers before one too busy to."""

    def written(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:  # (gone as it's looked at)
            return 0.0

    busy = None
    for path in sorted(config.home().glob("desk_watch_*.json"), key=written, reverse=True):
        number = path.stem.removeprefix("desk_watch_")
        if number.isdecimal() and (link := at(int(number), other_process=True)) is not None:
            if not link.busy:
                return link
            busy = busy or link
    return busy


# Which folders have a desk open, for a process that reads another one (JOB_APPLY_HOME): a file for each running desk,
# by its port, in the person's own home, whatever folder the desk is for. It holds no key, no path and nothing of what
# is in the folder: its name alone, and a digest to tell two of one name apart
DESKS_DIR = "~/.job-apply-desks"
OTHER_SECONDS = 1.0  # how long a desk named there is given to take a connection


def _desks_dir() -> Path:
    return Path(os.environ.get("JOB_APPLY_DESKS") or DESKS_DIR).expanduser()  # (the variable: the tests')


def _this_folder() -> dict[str, str]:
    folder = os.path.realpath(config.home())
    return {"folder": os.path.basename(folder) or "a drive's own folder",
            "which": hashlib.sha256(os.path.normcase(folder).encode("utf-8", "replace")).hexdigest()[:16]}


def say_open(port: int) -> None:
    """Say that a desk runs on `port` for this folder. Never a start's trouble."""
    with contextlib.suppress(OSError):
        folder = _desks_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / f"{port}.json"
        path.unlink(missing_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"port": port, "pid": os.getpid(), **_this_folder()}, f)


def say_closed(port: int) -> None:
    """The desk on `port` has stopped: what say_open said is gone (another process's since is left)."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        path = _desks_dir() / f"{port}.json"
        if json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()


def other_folders() -> list[str]:
    """The names of the other folders a desk is open for now, each by its name alone: nothing is asked of those desks
    but whether something takes a connection there, and nothing in their folders is read."""
    names = set()
    here = _this_folder()["which"]
    with contextlib.suppress(OSError):
        for path in sorted(_desks_dir().glob("*.json")):
            try:
                said = json.loads(path.read_text(encoding="utf-8"))
                port, name = said["port"], said["folder"]
                if (said["which"] == here or not isinstance(name, str) or type(port) is not int
                        or _ended(said.get("pid"))):
                    continue
                with socket.create_connection(("127.0.0.1", port), timeout=OTHER_SECONDS):
                    names.add(" ".join(name.split())[:80])
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                continue
    return sorted(names)


def said_of_others(names: list[str]) -> str:
    """What Claude's tools say where the desk that's open is another folder's, and how the person points them at it."""
    which = " and ".join(f"\u201c{n}\u201d" for n in names)
    return (f"A Job Desk is open for another folder, {which}; Claude's tools read the folder "
            f"\u201c{_this_folder()['folder']}\u201d and nothing of the other. To have Claude work with the other, the "
            "person sets JOB_APPLY_HOME to that folder's path in the settings Claude starts with (\"env\" in Claude "
            "Code's settings.json), then restarts Claude: that is theirs to do, so ask them first.")


def browser_taken() -> str | None:
    """Why this process mustn't start a browser on the desk's profile now, or None: a desk in another process has it
    open or is at work on a job (one that can't say, as it's older or too busy to answer, is taken to). One profile
    serves both, and whichever started second would fail. A desk that is idle with its browser never opened leaves it
    free, and so does one of this very process, whose browser it is."""
    desk = sys.modules.get(f"{__package__}.desk")
    if desk is not None and desk._desk is not None:
        return None
    link = find()
    if link is None:
        return None
    if link.busy:
        return TAKEN
    try:
        return None if link.about().get("browser") is False else TAKEN
    except DeskGone:
        return None
    except LinkError as e:
        return OLDER if str(e) == OLDER else TAKEN


class Turn:
    """This process's turn to start a desk over the folder. Two started within a second of each other (the shortcut
    pressed twice, or it and Claude) each found no desk running and both started one, over one queue and one browser.
    Whoever makes START_FILE, which only one can, has the turn until its desk is there to be found (find); the file says
    whose it is. It never keeps every desk from opening: the file of a process that has ended is let go at once, one
    that runs and doesn't finish is waited on for START_WAIT, and a folder that takes no file is started in without."""

    _held: set[str] = set()  # (the turns this very process has: its pid in an older file is a dead process's)

    def __init__(self) -> None:
        self.path = config.home() / START_FILE
        self.mark = secrets.token_hex(8)
        self.held = False
        self._blank = False  # its file is made, but took no words (a full disk)
        self._began = _clock()
        self._before: object = self  # whose turn it waits on (a file's mark), and since when
        self._since = self._began
        self._no_file: float | None = None  # since when the folder has taken no file

    def take(self) -> bool:
        """Is it this start's turn now: it has made the file, or has waited as long as it will?"""
        now = _clock()
        try:
            config.ensure_home()
            file = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            self._no_file = None
        except OSError:  # (no file goes in this folder; or Windows is still taking the last one away)
            self._no_file = now if self._no_file is None else self._no_file
            return now - self._no_file >= NO_FILE_WAIT
        else:
            self.held = True
            self._held.add(self.mark)
            try:
                with os.fdopen(file, "w", encoding="utf-8") as f:
                    json.dump({"pid": os.getpid(), "mark": self.mark}, f)
            except OSError:
                self._blank = True
            return True
        pid, mark = self._read()
        if mark != self._before:
            self._before, self._since = mark, now
        if (pid == os.getpid() and mark not in self._held) or _ended(pid) or now - self._since >= START_WAIT:
            self._let_go(mark)
        return now - self._began >= 3 * START_WAIT  # (whatever keeps the file there: a desk all the same)

    def give_back(self) -> None:
        """The turn is over: its own file goes. (Windows keeps one that another start is reading at that moment: tried
        a few times, and one that stays goes once this process ends.)"""
        if not self.held:
            return
        self.held = False
        self._held.discard(self.mark)
        for _ in range(5):
            if (mark := self._read()[1]) != self.mark and not (self._blank and mark is None):
                return
            try:
                return self.path.unlink()
            except OSError:
                time.sleep(0.02)

    def _read(self) -> tuple[Any, Any]:
        """The pid and the mark in the file; None for what can't be read (one just made, and not written yet)."""
        try:
            said = json.loads(self.path.read_text(encoding="utf-8"))
            return said["pid"], said["mark"]
        except (OSError, ValueError, KeyError, TypeError):
            return None, None

    def _let_go(self, mark: Any) -> None:
        """Take the file with this `mark` away. One start at a time does, and looks at whose it is again first: of two
        that saw the same dead one, the second would else take away the file the first has made since."""
        one = self.path.with_suffix(".over")
        try:
            os.close(os.open(one, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError:
            if _clock() - self._began >= 2 * START_WAIT:  # (left by one that ended as it did this)
                with contextlib.suppress(OSError):
                    one.unlink()
            return
        with contextlib.suppress(OSError):
            if self._read()[1] == mark:
                self.path.unlink()
        with contextlib.suppress(OSError):
            one.unlink()


@contextlib.asynccontextmanager
async def turn_to_start() -> AsyncIterator[Link | None]:
    """Before a desk is made in this process (its queue, port and browser): the desk another process has, or has just
    finished starting, whose window is then the one to open; or None, and this process starts one before it lets go."""
    import asyncio  # (a second start that finds a desk needs none of it: desk_open)

    turn = Turn()
    try:
        link = await asyncio.to_thread(find)
        while link is None and not turn.take():
            await asyncio.sleep(START_LOOK)
            link = await asyncio.to_thread(find)
        if link is None:  # (one started between the look and the turn)
            link = await asyncio.to_thread(find)
        if link is not None:
            turn.give_back()
        yield link
    finally:
        turn.give_back()

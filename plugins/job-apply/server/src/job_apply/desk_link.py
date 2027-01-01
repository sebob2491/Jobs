"""The link from Claude to a Job Desk running in another process (the Start menu's, or another Claude session's), so
there is one desk whoever opened it: Claude's tools that have no desk of their own hand their calls to that one, and
open_job_desk opens its window rather than starting a second desk over the same folder, queue and browser.

A running desk keeps its port and key in its watch file (watch_path), in this folder and nowhere else. The key shows
saved passwords on a desk run on its own, so it never leaves this module for anything Claude reads: not in an answer,
an error, a log or a repr. The link speaks to 127.0.0.1 alone, with no proxy and no redirect. The desk runs only the
tools named in LINKED: nothing here changes a setting, shows a password, quits the desk or submits."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import IO, Any

from . import config

# The tools of server.py a running desk will run for another process, by name (desk.Desk.claude_view). No other.
LINKED = frozenset({
    "mail_requests",
    "give_mail",
    "indeed_requests",
    "give_indeed",
})
MOST_BYTES = 2 * 1024 * 1024  # the largest call the desk reads
ANSWER_SECONDS = 20  # how long a call waits for the desk's answer
SLOW_ANSWERS = {"desk_apply": 120}  # and the tools that are given longer
OLDER = ("The Job Desk that's open is an older version. Press Update now in its Settings, under Updates and about.")


class LinkError(Exception):
    """Why the running desk didn't do what was asked, in words for the person: never with its key or address."""


def watch_path(port: int) -> Path:
    """Where a running desk keeps its port and key, for this link and Claude's watch of its mail requests
    (job-apply-wait-mail): the person's alone to read, and gone as the desk stops. Never on a command line, where other
    programs see it."""
    return config.home() / f"desk_watch_{port}.json"


def watch_command(port: int) -> str:
    """The command Claude runs in the background to wait for the mail requests of the desk on `port`: the same in Git
    Bash, PowerShell and a Unix shell, and with no key in it (the watch reads that desk's watch file). The server folder
    is this process's own: the one Claude's uv runs."""
    server = (config.PLUGIN_ROOT / "server").as_posix()
    return f'uv run --quiet --frozen --project "{server}" job-apply-wait-mail --desk "{watch_path(port).as_posix()}"'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """An answer that sends the call elsewhere is no answer: the key goes to the port it was meant for and nowhere."""

    def redirect_request(self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str,
                         headers: Message, newurl: str) -> None:
        return None


def opener() -> urllib.request.OpenerDirector:
    """How the desk on this computer is asked: straight (127.0.0.1 is never behind a proxy), and never onwards."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


class Link:
    """A running desk, by its port and key."""

    __slots__ = ("_token", "port")

    def __init__(self, port: int, token: str) -> None:
        self.port = port
        self._token = token

    def __repr__(self) -> str:
        return f"Link(port={self.port})"

    def page_address(self) -> str:
        """The desk's page with its key in it: for the person's own second start (desk_open), never for Claude."""
        return f"http://127.0.0.1:{self.port}/?t={self._token}"

    def window_address(self) -> str | None:
        """An address with a one-time code to open the desk's window with, or None (desk_open.window_address)."""
        from . import desk_open

        return desk_open.window_address(self.page_address())

    def call(self, tool: str, args: dict[str, Any]) -> Any:
        """What the desk's `tool` answered when run with `args` in the desk's own process."""
        return self._ask(json.dumps({"tool": tool, "args": args}).encode("utf-8"),
                         SLOW_ANSWERS.get(tool, ANSWER_SECONDS))

    def emailed_codes(self) -> Any:
        """The desk's answer to "should Claude watch for its mail requests?" (Desk.mail_watch), with the watch command
        built from this process's server folder."""
        said = self._ask(None, ANSWER_SECONDS)
        codes = said.get("emailed_codes") if isinstance(said, dict) else None
        if isinstance(codes, dict):
            codes["watch_command"] = watch_command(self.port)
        return codes

    def _ask(self, data: bytes | None, seconds: float) -> Any:
        """/api/claude, asked (with `data`: a POST) and read. Every failure is a LinkError in words of this module's or
        the desk's own: an exception's words are never passed on, as one can quote the header that holds the key."""
        late = (f"The Job Desk didn't answer in {seconds:g} seconds. It may still be doing it: look at its page "
                "before trying again.")
        gone = "The Job Desk stopped answering. Open it again with open_job_desk()."
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/claude", data=data,
                                             headers={"x-desk-token": self._token, "content-type": "application/json"})
            with opener().open(request, timeout=seconds) as answer:
                return json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:  # (the route itself, or a tool it doesn't know yet)
                raise LinkError(OLDER) from None
            said = None
            with contextlib.suppress(OSError, ValueError, AttributeError, http.client.HTTPException):
                said = json.loads(e.read().decode("utf-8")).get("error")
            raise LinkError(said if isinstance(said, str) and e.code != 403 else gone) from None
        except urllib.error.URLError as e:
            raise LinkError(late if isinstance(e.reason, TimeoutError) else gone) from None
        except TimeoutError:
            raise LinkError(late) from None
        except (OSError, ValueError, http.client.HTTPException):
            raise LinkError(gone) from None


def at(port: int, other_process: bool = False) -> Link | None:
    """The desk running on `port`, or None: its watch file's key, as the desk answering there takes it (asked
    /api/safety). With `other_process`, a desk of this very process doesn't count."""
    try:
        said = json.loads(watch_path(port).read_text(encoding="utf-8"))
        token = said["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(token, str) or not token or said.get("port") != port:
        return None
    if other_process and said.get("pid") == os.getpid():
        return None
    try:
        ask = urllib.request.Request(f"http://127.0.0.1:{port}/api/safety", headers={"x-desk-token": token})
        with opener().open(ask, timeout=5) as answer:
            if answer.status != 200:
                return None
    except (OSError, ValueError, http.client.HTTPException):
        return None  # nothing on the port (a desk that ended without tidying up), or something else there
    return Link(port, token)


def find() -> Link | None:
    """This folder's running desk in another process, or None: the watch files, newest first, each asked."""

    def written(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:  # (gone as it's looked at)
            return 0.0

    for path in sorted(config.home().glob("desk_watch_*.json"), key=written, reverse=True):
        number = path.stem.removeprefix("desk_watch_")
        if number.isdecimal() and (link := at(int(number), other_process=True)) is not None:
            return link
    return None

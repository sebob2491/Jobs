"""Opening the Job Desk (job-apply-desk, the shortcut): where a desk already runs on the port, its page is opened and
nothing else is loaded; where none does, the desk itself is (desk.serve). A second press of the shortcut only asks a
question of a desk that is there, so it imports the profile's reader and the window and none of what a desk is made of
(the server, the job search, the browser's driver), which take most of a second."""

from __future__ import annotations

import argparse
import http.client
import json
import re
import sys
import urllib.request
from urllib.parse import parse_qs, urlsplit

from . import config, desk_link, people, window
from .desk_link import watch_path as watch_path  # (kept here too, where it's always been)

DEFAULT_PORT = 8765


def _desk_window() -> str:
    """settings.desk_window, as the profile has it now: "app" (the desk's page in a window of its own) or "tab" (in
    a tab of the person's usual browser); its default while the profile doesn't read."""
    try:
        return config.Profile.load().settings.desk_window
    except Exception:
        return config.DESK_WINDOW_DEFAULT


def running_desk(port: int) -> desk_link.Link | None:
    """The Job Desk already running on this port, or None: its watch file's key (watch_path), as the desk answering on
    the port takes it (desk_link.at). A second start (the Start menu's Job Desk pressed again, or one Claude's plugin
    serves) has that desk open its window, and never starts a second desk on another port with the same queue and
    browser."""
    return desk_link.at(port)


def window_address(url: str) -> str | None:
    """For a desk from before 0.4.106, whose watch file has the page's key: the running desk at `url` (with that key)
    asked for an address with a one-time code (/api/window), to open its window with. None where it can't give one (a
    desk from before /api/window, or one that doesn't answer in time): open_running then opens `url` itself, in a
    tab."""
    parts = urlsplit(url)
    token = parse_qs(parts.query).get("t", [""])[0]
    # (nothing is sent after the headers: an answer that came before what was sent had been read made Windows reset
    # the connection now and then, and the second start then opened a tab: the Windows check of Nov 10)
    ask = urllib.request.Request(f"http://127.0.0.1:{parts.port}/api/window", data=b"", method="POST",
                                 headers={"x-desk-token": token, "content-type": "application/json"})
    try:
        opener = desk_link.straight_opener()
        with opener.open(ask, timeout=5) as answer:
            coded = json.loads(answer.read().decode("utf-8")).get("url")
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return None
    # (only the running desk's own page, with a code, is opened: whatever else answers on that port can't send the
    # window anywhere else)
    own = f"http://127.0.0.1:{parts.port}/?c="
    if not isinstance(coded, str) or not re.fullmatch(re.escape(own) + r"[A-Za-z0-9_-]+", coded):
        return None
    return coded


def on_a_terminal() -> bool:
    """Is what's printed read by a person at a terminal? (Under pythonw there is no stdout at all.)"""
    return sys.stdout is not None and sys.stdout.isatty()


def open_running(link: desk_link.Link, open_browser: bool) -> None:
    """A second start's whole work: have the desk already running open its window, and say so. Nothing it says or is
    told holds the page's key, but for an older desk's: its address on the person's own terminal alone (what runs this
    may be Claude's)."""
    said, url = "The Job Desk is already running", link.page_address()
    said += f": {url}" if url is not None and on_a_terminal() else "."
    if not open_browser:
        said += " Run this without --no-browser to open its window."
    # (an older desk with no code to give: the address with the key, in a tab of the usual browser, never on a browser's
    # command line, where a window's address goes: the review of Nov 9)
    elif link.open_window() or (url is not None and window.open_window(url, "tab")):
        said += " Its window was opened."
    else:
        said += f" {desk_link.how_to_see_it()}"
    print(said, flush=True)


def main(argv: list[str] | None = None) -> int:
    """Open the Job Desk: the page of the one already running, or else a desk run on its own (without Claude Code)."""
    ap = argparse.ArgumentParser(description="Open the Job Desk")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-browser", action="store_true", help="don't open the Job Desk's window")
    ap.add_argument("--sign-in", action="store_true",
                    help="started by the computer at sign-in (startup.py): the first person's desk, whoever was chosen")
    args = ap.parse_args(argv)
    if not args.sign_in:
        given = list(sys.argv[1:] if argv is None else argv)
        if (ended := people.over_the_chosen("job_apply.desk_open", given)) is not None:
            return ended
    # (on that port, or on another where that one was taken: one desk over this folder)
    if (link := running_desk(args.port) or desk_link.find()) is not None:
        open_running(link, not args.no_browser)
        return 0
    from . import desk

    return desk.serve(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())

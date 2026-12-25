"""Opening the Job Desk (job-apply-desk, the shortcut): where a desk already runs on the port, its page is opened and
nothing else is loaded; where none does, the desk itself is (desk.serve). A second press of the shortcut only asks a
question of a desk that is there, so it imports the profile's reader and the window and none of what a desk is made of
(the server, the job search, the browser's driver), which take most of a second."""

from __future__ import annotations

import argparse
import http.client
import json
import re
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import config, window

DEFAULT_PORT = 8765


def watch_path(port: int) -> Path:
    """Where a running desk keeps its port and key for Claude's watch of its mail requests (job-apply-wait-mail): the
    person's alone to read, and gone as the desk stops. Never on a command line, where other programs see it."""
    return config.home() / f"desk_watch_{port}.json"


def _desk_window() -> str:
    """settings.desk_window, as the profile has it now: "app" (the desk's page in a window of its own) or "tab" (in
    a tab of the person's usual browser); its default while the profile doesn't read."""
    try:
        return config.Profile.load().settings.desk_window
    except Exception:
        return config.DESK_WINDOW_DEFAULT


def running_desk(port: int) -> str | None:
    """The page of a Job Desk already running on this port, or None: its watch file's key (watch_path), as the desk
    answering on the port takes it. A second start (the Start menu's Job Desk pressed again, or one Claude's plugin
    serves) opens that desk's page, never a second desk on another port with the same queue and browser."""
    try:
        said = json.loads(watch_path(port).read_text(encoding="utf-8"))
        token = said["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(token, str) or not token or said.get("port") != port:
        return None
    ask = urllib.request.Request(f"http://127.0.0.1:{port}/api/safety", headers={"x-desk-token": token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # (127.0.0.1 is never behind a proxy)
    try:
        with opener.open(ask, timeout=5) as answer:
            if answer.status != 200:
                return None
    except (OSError, ValueError, http.client.HTTPException):
        return None  # nothing on the port (a desk that ended without tidying up), or something else there
    return f"http://127.0.0.1:{port}/?t={token}"


def window_address(url: str) -> str | None:
    """For a second start: the running desk at `url` (running_desk's, with its key) asked for an address with a
    one-time code (/api/window), to open its window with. None where it can't give one (a desk from before
    /api/window, or one that doesn't answer in time): main then opens `url` itself, in a tab."""
    parts = urlsplit(url)
    token = parse_qs(parts.query).get("t", [""])[0]
    # (nothing is sent after the headers: an answer that came before what was sent had been read made Windows reset
    # the connection now and then, and the second start then opened a tab: the Windows check of Nov 10)
    ask = urllib.request.Request(f"http://127.0.0.1:{parts.port}/api/window", data=b"", method="POST",
                                 headers={"x-desk-token": token, "content-type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # (127.0.0.1 is never behind a proxy)
    try:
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


def main(argv: list[str] | None = None) -> int:
    """Open the Job Desk: the page of the one already running, or else a desk run on its own (without Claude Code)."""
    ap = argparse.ArgumentParser(description="Open the Job Desk")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-browser", action="store_true", help="don't open the Job Desk's window")
    args = ap.parse_args(argv)
    if (url := running_desk(args.port)) is not None:
        print(f"The Job Desk is already running: {url}", flush=True)
        if not args.no_browser:
            coded = window_address(url)
            if coded is not None:
                window.open_window(coded, _desk_window())
            else:
                # (no code to be had: the address with the key, in a tab of the usual browser, never on a browser's
                # command line, where a window's address goes: the review of Nov 9)
                window.open_window(url, "tab")
        return 0
    from . import desk

    return desk.serve(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())

"""Claude's watch for the Job Desk's mail requests (settings.email_codes, with no working email app password on the
desk): waits until a job on the desk is waiting on an emailed code or link that Claude may read through the Gmail
connector, then says so in a line and ends. The desk answers one request after 19 minutes at most, so this asks it
again itself, for 110 minutes in all (--for): Claude runs it in the background (its Bash tool wakes Claude as it ends,
and stops it at two hours), and is woken only when there's something to do.

    uv run --project <plugin>/server job-apply-wait-mail --desk <the desk's watch file>

The command open_job_desk() and mail_requests() give names the running desk's watch file (desk.watch_path: its port
and the link's key, readable by the person alone), so no key is ever on the command line. It answers only whether
there's something to do: never which job, nor anything of the person's mail.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config, desk_link, people

WAIT = 19 * 60  # seconds the desk is asked to wait at most (pipeline.MAIL_WATCH_MAX)
SLACK = 60  # and seconds more this waits on its answer
SOON = 5  # seconds before asking again a desk that answered long before it was asked to
FOR = 110 * 60  # seconds the watch goes on asking, in all: under the Bash tool's two hours (WATCH_TIMEOUT_MS)


def _newest_desk() -> Path | None:
    """The newest running desk's watch file, when none is named."""
    found = sorted(config.home().glob("desk_watch_*.json"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def watch(desk: Path | None, wait: int = WAIT, total: int | None = None) -> tuple[int, str]:
    """The watch: its exit status and its one line. The desk is asked to wait `wait` seconds at a time, again while it
    answers that nothing is due yet, until `total` seconds have gone by (none given: asked once). The watch file is read
    anew before each request: a desk that stopped takes it away first, and is then not asked again."""
    path: Path | None = desk
    end = time.monotonic() + (wait if total is None else total)
    while True:
        asked = time.monotonic()
        left = max(1, min(wait, int(end - asked)))
        try:
            if path is None:
                path = _newest_desk()  # (one gone as it's looked at: as none at all)
            if path is None:
                raise FileNotFoundError("no watch file")
            info = json.loads(path.read_text(encoding="utf-8"))
            port, token = int(info["port"]), str(info["token"])
        except (OSError, ValueError, KeyError, TypeError):
            return 1, ("The Job Desk isn't open (it has no watch file), so there's nothing to watch: stop watching, "
                       "and start again after open_job_desk().")
        request = urllib.request.Request(f"http://127.0.0.1:{port}/api/mail/wait?wait={left}",
                                         headers={"x-desk-token": token,
                                                  "x-desk-folder": config.folder_mark(path.parent)})
        # (straight to this computer's own desk: never through a proxy the environment names, nor on to where an answer
        # sends the key)
        opener = desk_link.straight_opener()
        try:
            with opener.open(request, timeout=left + SLACK) as answer:
                said = json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return 1, (f"The Job Desk on port {port} turned the watch down ({e.code}): it isn't the desk that wrote "
                       f"{path.name}. Stop watching, and start again after open_job_desk().")
        except (OSError, ValueError) as e:
            return 1, (f"The Job Desk isn't open on port {port} any more ({type(e).__name__}): stop watching, and "
                       "start again after open_job_desk().")
        if not isinstance(said, dict):
            return 1, "The Job Desk's answer didn't read. Call mail_requests()."
        if said.get("due"):
            return 0, "A job on the Job Desk is waiting on an emailed code or link: call mail_requests()."
        if not said.get("watch"):
            why = said.get("why") or "the desk says so"
            return 0, f"Nothing left to watch ({why}). Call mail_requests() to confirm."
        if end - time.monotonic() < 1:
            return 0, "Nothing yet. Call mail_requests(), then run this watch again in the background."
        if time.monotonic() - asked < left / 2:  # (a desk that is closing answers at once: not asked in a tight loop)
            time.sleep(SOON)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Wait for the Job Desk's next mail request (for Claude's Gmail watch)")
    ap.add_argument("--desk", type=Path, help="the desk's watch file (open_job_desk() names it)")
    ap.add_argument("--wait", type=int, default=WAIT, help="seconds one request waits at most (1 to %(default)s)")
    ap.add_argument("--for", type=int, default=FOR, dest="total",
                    help="seconds to go on asking, in all (1 to %(default)s)")
    args = ap.parse_args(argv)
    if args.desk is None:  # (a desk that is named is asked whoever it is for: the watch file says whose)
        given = list(sys.argv[1:] if argv is None else argv)
        if (ended := people.over_the_chosen("job_apply.mailwatch", given)) is not None:
            return ended
    status, line = watch(args.desk, max(1, min(WAIT, args.wait)), max(1, min(FOR, args.total)))
    print(line, flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())

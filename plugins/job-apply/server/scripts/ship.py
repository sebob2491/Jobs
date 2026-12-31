"""A pull request's last steps, in two commands that say only what matters: for whoever ships a version (Claude's
sessions above all, for whom every look at a run costs the whole conversation read again).

    python3 scripts/ship.py wait <pull request>       # until GitHub's checks are done; then the tests that failed
    python3 scripts/ship.py release <pull request> --reviewed [--message file] [--no-version]

`wait` prints a line when all passed, else each failed check with its FAILED lines. `release` merges (squash) only the
very commit looked at, and only with every check passed, no open review thread and nothing uncommitted here; then it
restarts the branch from main and, unless --no-version, waits for the version's Release with its installer.
--reviewed is the shipper's word that the review was READY, or that the change needs none (CLAUDE.md, "Shipping a
change").
Everything goes through `gh api` (REST) and git. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO = "sebob2491/Jobs"
TOP = Path(__file__).resolve().parents[4]
FEWEST = 18  # (checks a pull request has: fewer means they haven't all been listed yet)
STAMP = re.compile(r"^\S+Z ")
TOLD = re.compile(r"^(FAILED|ERROR) |^Found \d+ errors?|^E  +\w*(Error|Exception)\b|##\[error\](?!Process completed)")


def told(log: str, most: int = 12) -> list[str]:
    """A failed job's log cut down to its failed tests and errors, each once, `most` lines at most."""
    lines = [STAMP.sub("", line).strip()[:220] for line in log.splitlines()]
    found = list(dict.fromkeys(line for line in lines if TOLD.search(line)))
    return found[:most] + ([f"... and {len(found) - most} more"] if len(found) > most else [])


def standing(runs: list[dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    """Whether a commit's checks are all done, and those that didn't pass."""
    done = len(runs) >= FEWEST and all(r["status"] == "completed" for r in runs)
    return done, [r for r in runs if r["status"] == "completed" and r["conclusion"] != "success"]


def held(pull: dict[str, Any], runs: list[dict[str, Any]], open_threads: int, here: str, dirty: bool,
         reviewed: bool) -> list[str]:
    """Why this pull request can't be merged now, each in a few words; nothing when it can."""
    done, bad = standing(runs)
    why = []
    if pull.get("state") != "open":
        why.append("it isn't open")
    if not reviewed:
        why.append("--reviewed wasn't given")
    if not done:
        why.append(f"its checks aren't all done ({len(runs)} listed)")
    if bad:
        why.append("not passed: " + ", ".join(r["name"] for r in bad))
    if not pull.get("mergeable"):
        why.append("GitHub can't merge it (a conflict, or not known yet)")
    if open_threads:
        why.append(f"{open_threads} review thread(s) open")
    if pull["head"]["sha"] != here:
        why.append("the commit here isn't its last one")
    if dirty:
        why.append("something here isn't committed")
    return why


def _run(*args: str) -> str:
    return subprocess.run(args, cwd=TOP, capture_output=True, text=True, encoding="utf-8", check=True).stdout


def _api(path: str, *args: str) -> Any:
    return json.loads(_run("gh", "api", f"repos/{REPO}/{path}", *args) or "null")


def _checks(sha: str) -> list[dict[str, Any]]:
    return _api(f"commits/{sha}/check-runs?per_page=100")["check_runs"]


def _patient(read: Any) -> Any:
    """GitHub not answering once is no answer about the checks: asked again a few times, half a minute apart."""
    for left in range(5, -1, -1):
        try:
            return read()
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            if not left:
                raise
            time.sleep(30)


def wait(number: int, minutes: int = 40) -> int:
    sha = _patient(lambda: _api(f"pulls/{number}"))["head"]["sha"]
    until = time.monotonic() + minutes * 60
    runs: list[dict[str, Any]] = []
    done, bad = standing(runs)
    while time.monotonic() < until:
        runs = _patient(lambda: _checks(sha))
        done, bad = standing(runs)
        if done:
            break
        time.sleep(30)
    print(f"{REPO}#{number} at {sha[:7]}: {len(runs)} checks, {len(bad)} not passed" + ("" if done else ", NOT DONE"))
    for r in bad:
        print(f"- {r['name']}: {r['conclusion']}")
        if r["conclusion"] == "failure":
            log = subprocess.run(["gh", "api", f"repos/{REPO}/actions/jobs/{r['id']}/logs"], cwd=TOP,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
            print("".join(f"    {line}\n" for line in told(log)), end="")
    return 0 if done and not bad else 1


def release(number: int, reviewed: bool, message: Path | None, version: bool) -> int:
    pull = _api(f"pulls/{number}")
    sha, branch = pull["head"]["sha"], pull["head"]["ref"]
    threads = [t for t in _api(f"pulls/{number}/ccr/review_threads") or []
               if not (t.get("is_resolved") or t.get("isResolved") or t.get("resolved"))]
    why = held(pull, _checks(sha), len(threads), _run("git", "rev-parse", "HEAD").strip(),
               bool(_run("git", "status", "--porcelain").strip()), reviewed)
    if why:
        print(f"{REPO}#{number} not merged: " + "; ".join(why))
        return 1
    words = message.read_text(encoding="utf-8").strip() if message else ""
    out = _api(f"pulls/{number}/merge", "-X", "PUT", "-f", "merge_method=squash", "-f", f"sha={sha}",
               "-f", f"commit_title={pull['title']} ({REPO}#{number})", "-f", f"commit_message={words}")
    print(f"merged as {out['sha'][:7]}")
    _run("git", "fetch", "-q", "origin", "main")
    _run("git", "checkout", "-q", "-B", branch, "origin/main")
    _run("git", "push", "-q", f"--force-with-lease={branch}:{sha}", "origin", branch)
    print(f"{branch} is at main again")
    if not version:
        return 0
    manifest = TOP / "plugins/job-apply/.claude-plugin/plugin.json"
    tag = "job-apply-v" + json.loads(manifest.read_text(encoding="utf-8"))["version"]
    for _ in range(45):
        latest = _patient(lambda: _api("releases/latest"))
        if latest["tag_name"] == tag and {a["name"] for a in latest["assets"]} >= {"JobDeskSetup.exe",
                                                                                   "JobDeskSetup.exe.sha256"}:
            print(f"{tag} is out, with its installer")
            return 0
        time.sleep(20)
    print(f"{tag} isn't out after 15 minutes: look at the windows-installer workflow")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A pull request's last steps: its checks, its merge, its Release.")
    todo = parser.add_subparsers(dest="todo", required=True)
    one = todo.add_parser("wait")
    one.add_argument("number", type=int)
    two = todo.add_parser("release")
    two.add_argument("number", type=int)
    two.add_argument("--reviewed", action="store_true", help="the review was READY, or the change needs none")
    two.add_argument("--message", type=Path, help="the merge commit's words (its attribution lines)")
    two.add_argument("--no-version", action="store_true", help="no version changed: wait for no Release")
    args = parser.parse_args(argv)
    if args.todo == "wait":
        return wait(args.number)
    return release(args.number, args.reviewed, args.message, not args.no_version)


if __name__ == "__main__":
    sys.exit(main())

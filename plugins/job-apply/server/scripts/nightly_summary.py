"""The nightly live check's results in a few lines, for a session to read instead of the issue's
whole body or a run's logs.

    uv run python scripts/nightly_summary.py                       # each check's outcomes, counted
    uv run python scripts/nightly_summary.py --check accounts      # one line per employer of a check
    uv run python scripts/nightly_summary.py --changes             # the last run's changes, sorted: better,
        # expected (a site's or the rules': a bot check, an account step practice runs never take, a site
        # error, no openings), and to look at (likely the desk's: read these first)
    uv run python scripts/nightly_summary.py --tables              # Where It Stands' employer tables (markdown)
    uv run python scripts/nightly_summary.py --handled             # data/desk_handled.yaml's employers (YAML),
        # less the ones that flip (the trend issue's; each left out said on stderr)
    uv run python scripts/nightly_summary.py --trend [N]           # the trend issue's last N runs (14), newest
        # first: each check's employers at the review page / checked (search: works / checked), the median seconds
        # an employer took, and the employers that flip (their result changed 3 times or more in their last 10 runs)
    uv run python scripts/nightly_summary.py --artifacts DIR_OR_ZIP [--companies "KLA,Intel"]
        # each named employer's steps from a run's saved results (a live-* artifact, unzipped or not):
        # every round's status, reason, last log lines, questions (with their choices) and the page's
        # errors, its buttons and its unanswered boxes (live_smoke.py's "final_form")
    uv run python scripts/nightly_summary.py --import-fixtures DIR_OR_ZIP [--companies "KLA"] [--replace]
        # the pages a run stopped on, already scrubbed (its fixtures/ folders), into tests/fixtures/live:
        # tests/test_live_fixtures.py then checks every night's stops offline
    uv run python scripts/nightly_summary.py --digest --body-file B --comment-file C [--trend-body T] [--unfinished
        "hr"] [--logs L ...] [--probes DIR] [--run-url U]
        # what needs a person, as one comment (the workflow posts it to the issue), or nothing on a quiet night: an
        # employer that went backwards, a check that didn't finish, desk_handled.yaml's drift, a probes desk
        # failure, a test inbox that refused its login
    uv run python scripts/nightly_summary.py --probes DIR_OR_ZIP [--companies "KLA"]
        # the weekly probes' results (a live-probes artifact: scripts/live_probes.py): the desk's failures and what
        # couldn't be checked this week (the site's or the person's), each under its own heading, then each reset
        # tenant's passes, step by step, and each tailored-resume employer's verdict; with --companies, those runs'
        # steps too
    uv run python scripts/nightly_summary.py --compare-platforms LINUX WINDOWS
        # the Windows pipeline check (an os-windows artifact) against the Linux one of the same run (live-pipeline):
        # the employers where Windows got less far
    uv run python scripts/nightly_summary.py --compare-shapes PLAIN AWKWARD
        # Sundays' awkward-profile check (a shape-awkward artifact: live_smoke.py --profile-shape awkward) against the
        # plain pipeline check of the same run (its live-pipeline artifact), zips or folders: the employers where the
        # awkward profile got less far (the plain one reached the review page, it didn't), and the values audit's
        # warnings (live_audit.py) that only the awkward profile's review pages drew

The issue ("Nightly live check", #54) is read over GitHub's public API, no sign-in needed; `--issue-file`
reads a saved copy instead. The trend issue ("Nightly live trends", label live-trends: the last 60 runs) is
read the same way, found by its label; `--trend-file` reads a saved copy (its API JSON). With `--issue-file`,
the trend comes only from `--trend-file`: nothing is fetched. A run's artifacts need a signed-in download (the
GitHub tools' artifact link, fetched with curl), then `--artifacts` reads them here.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
import tempfile
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_audit  # (scripts/live_audit.py, beside this one: the review pages' values)
import live_compare  # (scripts/live_compare.py, beside this one)
import live_probes  # (scripts/live_probes.py, beside this one: the weekly probes' results)

REPO = "sebob2491/Jobs"
HANDLED_FILE = Path(__file__).resolve().parents[2] / "data" / "desk_handled.yaml"
ISSUE = 54
TREND_LABEL = "live-trends"  # (the trend issue's own label: the issue above has live-check)
CHECKS = ("pipeline", "hr", "accounts", "search", "finance")
HANDLED_FLIPS = ("accounts", "pipeline")  # the checks whose flipping employers --handled leaves out


def fetch(url: str) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "job-apply-nightly-summary"})
    with urllib.request.urlopen(request, timeout=30) as response:  # (a fixed https address)
        return json.load(response)


def issue_body(path: str | None = None) -> str:
    if path:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data["body"] if isinstance(data, dict) else str(data)
    return fetch(f"https://api.github.com/repos/{REPO}/issues/{ISSUE}")["body"]


# a changes comment's first line (live_compare.render_comment): "3 changes since the last nightly live check ..."
_CHANGES_HEAD = re.compile(r"^\d+ changes? since the last nightly live check")
COMMENTS_PAGE = 30  # comments read a page at a time, newest page first
COMMENT_PAGES = 3  # and at most this many pages back


def last_comment() -> str:
    """The newest changes comment on the issue (live_compare's), passing over the ones after it that aren't one: the
    "Needs a person" digest posted after it (the review of stop-codes, Oct 18: --changes read the digest and found no
    change at all), or a person's. "" when none of the last few pages has one."""
    issue = fetch(f"https://api.github.com/repos/{REPO}/issues/{ISSUE}")
    n = issue.get("comments") or 0
    page = -(-n // COMMENTS_PAGE)  # (the last page: GitHub lists the oldest first)
    for at in range(page, max(page - COMMENT_PAGES, 0), -1):
        got = fetch(f"https://api.github.com/repos/{REPO}/issues/{ISSUE}/comments?per_page={COMMENTS_PAGE}&page={at}")
        for comment in reversed(got or []):
            body = str((comment or {}).get("body") or "")
            if _CHANGES_HEAD.match(body):
                return body
    return ""


# --- the trend issue: the last runs, and the employers that flip ----------------------------------------------

class NoTrend(Exception):
    """The trend issue couldn't be read (its reason in its message)."""


def load_trend(path: str | None = None, *, offline: bool = False) -> live_compare.Trend:
    """The trend issue's history: from a saved copy (the issue's API JSON, or a list of issues as the API or
    `gh issue list --json` gives them), else fetched by its label (none when `offline`). NoTrend when it can't be."""
    if not path and offline:
        raise NoTrend("--issue-file without --trend-file: nothing is fetched")
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8")) if path else \
            fetch(f"https://api.github.com/repos/{REPO}/issues?labels={TREND_LABEL}&state=all&per_page=10")
    except (OSError, ValueError) as e:  # (no network, an HTTP error, a file that isn't there or isn't JSON)
        raise NoTrend(f"{type(e).__name__}: {e}") from e
    if isinstance(data, list):
        issue = live_compare.find_issue(data, live_compare.TREND_TITLE)
        if issue is None:
            raise NoTrend(f"no issue titled {live_compare.TREND_TITLE!r} with the label {TREND_LABEL}")
        data = issue
    trend = live_compare.read_trend(data.get("body") if isinstance(data, dict) else str(data))
    if trend is None:
        raise NoTrend("its body holds no saved history")
    return trend


def trend_lines(trend: live_compare.Trend, runs: int = live_compare.TREND_SHOWN) -> list[str]:
    """The last `runs` runs, newest first: each check's employers at the review page out of those checked (search: works
    out of those checked) and the median seconds an employer took; then the employers that flip."""
    shown = trend.runs[-runs:][::-1] if runs > 0 else []
    checks = live_compare._ordered({c for run in shown for c in run["checks"]})
    out = [f"the last {len(shown)} run(s), newest first: each check's employers at the review page / checked (search: "
           "works / checked), and the median seconds an employer took (- a check that didn't finish or didn't run)"]
    for run in shown:
        cells = []
        for check in checks:
            one = run["checks"].get(check)
            said = f"{one['reached']}/{one['total']}" if one else "-"
            if one and one.get("median_seconds") is not None:
                said += f" {one['median_seconds']} s"
            cells.append(f"{check} {said:<13}")
        out.append(f"{run['at']}  " + " ".join(cells).rstrip())
    flip = live_compare.flipping(trend)
    if not flip:
        out.append(f"flipping: none ({live_compare.FLIP_MIN} changes or more in an employer's last "
                   f"{live_compare.FLIP_WINDOW} runs)")
    else:
        out.append(f"flipping ({live_compare.FLIP_MIN} changes or more in their last {live_compare.FLIP_WINDOW} runs; "
                   "R at the review page or search works, x not, - not checked; oldest first):")
        for check, found in flip.items():
            out += [f"  {check}: {name} {said} ({n} changes)" for name, said, n in found]
    if alike := live_compare.failing_alike(trend):
        out.append(f"searches that failed the same way in each of their last {live_compare.TREND_FAILED} runs "
                   "(not a 429):")
        out += [f"  {name}: {way}" for name, way in alike]
    return out


def flippers(trend: live_compare.Trend, checks: tuple[str, ...] = HANDLED_FLIPS) -> dict[str, str]:
    """The employers that flip in these checks ({employer: why}), as --handled leaves them out."""
    out: dict[str, str] = {}
    for check, found in live_compare.flipping(trend).items():
        if check in checks:
            for name, said, n in found:
                why_ = f"{n} changes in the {check} check's last {live_compare.FLIP_WINDOW} runs: {said}"
                out[name] = f"{out[name]}; {why_}" if name in out else why_
    return out


def details(body: str) -> dict[str, dict[str, str]]:
    """Each check's employers' detail column, as the issue's tables show it, keyed by check."""
    titles = {live_compare._title(check): check for check in CHECKS}
    out: dict[str, dict[str, str]] = {}
    check = None
    for line in body.splitlines():
        if line.startswith("### "):
            heading = line[4:].strip()
            check = next((c for t, c in titles.items() if heading.startswith(t[:40])), None)
            continue
        m = re.match(r"^\| (.+?) \| `(.+?)` \| `?(.*?)`? \|$", line)
        if check and m and m.group(1) != "Employer":
            out.setdefault(check, {})[m.group(1)] = m.group(3)
    return out


def counted(state: dict[str, dict[str, str]]) -> str:
    lines = []
    for check, outcomes in state.items():
        tally = Counter(outcomes.values())
        lines.append(f"{check} ({len(outcomes)}): "
                     + ", ".join(f"{o} {n}" for o, n in sorted(tally.items(), key=lambda t: (-t[1], t[0]))))
    return "\n".join(lines)


def per_employer(check: str, state: dict[str, dict[str, str]], detail: dict[str, dict[str, str]],
                 width: int = 110) -> str:
    rows = []
    for name in sorted(state.get(check) or {}, key=str.lower):
        said = (detail.get(check) or {}).get(name, "")
        said = said.split(" · ", 1)[-1]
        rows.append(f"{name[:28]:28} {state[check][name]:24} {said[:width]}")
    return "\n".join(rows)


# --- Where It Stands' tables ---------------------------------------------------------

# Where a stop is and what the person does there, by its stop code (pipeline.STOP_CODES, which every round of a run
# carries since the review of Oct 18: live_compare puts it before the reason, "[step_not_saved] The page didn't move
# on..."). A place in _EXPECTED's words is a site's or the rules' doing. A few places name the site, or tell two of a
# code's stops apart, from the reason's words (_coded_why): never so that a reworded message moves between "look at"
# and "expected". tests/test_nightly_summary.py holds this to pipeline.STOP_CODES, code for code.
CODE_WHY: dict[str, tuple[str, str]] = {
    "questions": ("Questions only you can answer", "Answer them once; remembered"),
    "profile_gap": ("Details the profile lacks", "Add them to your profile once"),
    "degree_list": ("Degree list without the profile's degree", "Choose the closest honest one"),
    "box_refused_answer": ("A box refused the profile's answer", "Being looked into"),
    "box_not_filled": ("A box the desk couldn't fill", "Being looked into"),
    "upload_not_kept": ("An upload the page didn't keep", "Being looked into"),
    "skill_theirs": ("A skill you chose to take out is still there", "Delete it on the form, then press Carry on"),
    "resume_not_remade": ("The resume the desk made couldn't be made again", "Close the file, press Carry on"),
    "step_not_saved": ("Step not saved", "Being looked into"),
    "not_ready": ("Not ready to send: something is missing", "Add it in the desk's browser window, then Carry on"),
    "no_step_button": ("No step button found", "Being looked into"),
    "button_greyed": ("Step button greyed out", "Being looked into"),
    "no_way_in": ("Apply opened no application", "Being looked into"),
    "too_long": ("Too long without reaching the review page", "Being looked into"),
    "agreement_stayed": ("A notice or dialog stayed after its button", "Being looked into"),
    "blank_page": ("Blank page", "Being looked into"),
    "page_not_loaded": ("Page didn't finish loading", "Being looked into"),
    "site_error": ("Site error (the site's own page)", "Reload or open the posting later, then press Carry on"),
    "site_went_wrong": ("Site error (\"Something went wrong\")", "Being looked into"),
    "site_unreachable": ("The application's page couldn't be reached", "Being looked into"),
    "site_down": ("Site error (down for maintenance)", "Carry on once it's back"),
    "site_blocks": ("Site blocks automated browsers", "Apply in your own browser"),
    "try_later": ("Site error (it says try again later)", "Leave it a while, then press Carry on"),
    "posting_closed": ("No opening found (the posting closed)", "Nothing to apply to"),
    "application_ended": ("Site ended the application", "Look at it, then skip the job"),
    "bot_check": ("Bot check", "Solve it; the desk carries on"),
    "captcha": ("CAPTCHA", "Solve it; the desk carries on"),
    "cookie_banner": ("Cookie banner with no decline", "Choose in the banner (or turn on accept_cookies)"),
    "notice_theirs": ("AI or privacy notice", "Accepted for you (accept_notices); practice runs leave it"),
    "agreement_theirs": ("Privacy notice to accept", "Accepted for you (accept_notices)"),
    "sends_first": ("Sends your name and email first", "Press its Apply yourself"),
    "profile_dialog": ("Asks you to create a profile first",
                       "Press its Submit (it sends no application), then Carry on"),
    "practice_stop": ("Practice mode stops at a button that sends", "Press it yourself (practice sends nothing)"),
    "assessment": ("An assessment to take", "Take it, then press Carry on"),
    "screening": ("A tax credit screening", "Fill it in, then press Carry on"),
    "maybe_duplicate": ("May be a job applied to already", "Apply anyway, or Skip"),
    "posting_changed": ("The posting asks more than when it was picked", "Carry on, or Skip"),
    "server_limit": ("The site kept answering too many requests", "Carry on later, or Skip"),
    "not_ready": ("Not sure it is the whole application", "Look it over, then press Submit yourself"),
    "tailor": ("Waiting for a tailored resume", "Claude writes it, or use the usual resume"),
    "cover_letter": ("The first cover letter, to check", "Use it, or turn cover letters off"),
    "account_theirs": ("Account needed (sign-in)", "Sign in or create the account"),
    "account_form_filled": ("Account needed (site)", "The desk makes the account with its saved password"),
    "account_captcha": ("Account form (site) with a CAPTCHA", "Solve the CAPTCHA, create the account"),
    "security_questions": ("Account needed (site): security questions", "Answer them, create the account"),
    "account_form_more": ("Account form wants more", "Being looked into"),
    "account_step_failed": ("An account step the desk couldn't take", "Being looked into"),
    "sign_in_refused": ("Sign-in failed after the account was made", "Being looked into"),
    "reset_failed": ("Password reset didn't take", "Being looked into"),
    "reset_pending": ("Waiting on a password reset email", "Being looked into"),
    "email_code": ("Account needed (an emailed code)", "The desk reads it from the inbox"),
    "verify_pending": ("Account needed (a link to confirm the email)", "Open the emailed link"),
    "your_submit": ("Filled; its send button reads \"Apply\"", "Check it, press Apply"),
    "submit_not_allowed": ("Filled; its job system takes no automated Submit", "Check it, press Submit"),
    "account_as_you_apply": ("Account made as you apply", "Choose a password, press its Apply"),
    "review_errors": ("Review page shows errors", "Being looked into"),
    "not_submitted": ("Submit not pressed (see the run)", "Being looked into"),
    "submit_failed": ("Submit pressed; the form stayed", "Being looked into"),
    "check_submit": ("Submit pressed; no confirmation showed", "Check whether it went"),
    "restarted": ("Begun before the desk restarted", "Carry on with it, or skip it"),
}
# a detail's stop code, before its reason, and the job system the record said (live_compare.pipeline_outcome:
# "[code@workday]"), or that much of it a long posting's title left room for in the issue's table, where the cut is in
# the system's name ("[your_submit@successfa\u2026")
_CODED = re.compile(r"(?:^| \u00b7 )\[([a-z_]{1,40})(?:(?:@([a-z0-9_]{1,40}))?\] ?|@([a-z0-9_]{0,40})\u2026)")
_SYSTEM = re.compile(r"\b(BrassRing|Eightfold|Amazon|Workday|SuccessFactors|Oracle)\b")
_FORM_OF = re.compile(r"filled in (.+?)'s Create Account|^(.+?) asks for a few more details")


def stop_code(said: str) -> tuple[str, str]:
    """A detail's stop code and the reason after it; ("", the reason) for one without (from before the codes)."""
    m = _CODED.search(said)
    return (m.group(1), said[m.end():]) if m else ("", said.split(" \u00b7 ", 1)[-1])


def system_of(said: str) -> str:
    """The job system's name a detail's record carried ("[account_theirs@workday]": "Workday"), or "" for one from
    before the records had it (its reason's words then say it, as they did)."""
    m = _CODED.search(said)
    key, cut = (m.group(2) or "", m.group(3) or "") if m else ("", "")
    if not (key or cut) or key in ("company_site", "unknown", "custom"):
        return ""
    try:
        from job_apply.ats import ATS_NAMES
    except ImportError:  # (run without the server's package: the key as a name)
        return key.replace("_", " ").title()
    if cut:  # (the one system that starts so, or none)
        names = {name for k, name in ATS_NAMES.items() if k.startswith(cut)}
        return names.pop() if len(names) == 1 else ""
    return ATS_NAMES.get(key, key)


def _coded_why(code: str, d: str, system: str = "") -> tuple[str, str]:
    """CODE_WHY's place for a code, naming the site from the reason (`d`) where it can: the place stays in its bucket
    whatever the reason says. (Two stops that only a reason's words told apart have codes of their own: a detail cut
    short loses its words.)"""
    where, what = CODE_WHY[code]
    form = _FORM_OF.search(d)
    site = system or (next((g for g in form.groups() if g), "") if form else "")
    named = system or (found.group(1) if (found := _SYSTEM.search(d)) else "")
    if code == "account_theirs" and named:
        where = f"Account needed ({named})"
    elif code in ("account_form_filled", "account_captcha", "security_questions") and site:
        where = where.replace("(site)", f"({site})", 1)
    elif code == "profile_gap" and "past jobs" in d:
        where = "Past jobs' details the profile lacks"
    return where, what


def why(outcome: str, said: str) -> tuple[str, str]:
    """Where it stopped and what the person does there, from an outcome and its detail: by the stop's code (CODE_WHY)
    where the detail has one, else in the page's words (a comment or round from before the codes)."""
    code, d = stop_code(said)
    if outcome == "ready":
        return "Review page", "Check it, press Submit"
    if outcome == "no postings":
        return "No opening found", "Nothing to apply to"
    if outcome == "empty":  # (the search check's: answered, and found nothing anywhere)
        return "Search found nothing anywhere", "Being looked into"
    if code in CODE_WHY:
        return _coded_why(code, d, system_of(said))
    if "bot_check" in outcome:
        return "Bot check", "Solve it; the desk carries on"
    if "your_submit" in outcome:
        if "button that sends" in d:
            return "Filled; its send button reads \"Apply\"", "Check it, press Apply"
        return "Account made as you apply", "Choose a password, press its Apply"
    if "sign_in" in outcome or "email_code" in outcome:
        m = re.search(r"filled in (.+?)'s Create Account", d)
        if "CAPTCHA" in d:
            return (f"Account form ({m.group(1) if m else 'site'}) with a CAPTCHA",
                    "Solve the CAPTCHA, create the account")
        if m:
            return f"Account needed ({m.group(1)})", "The desk makes the account with its saved password"
        if "didn't sign in" in d:
            return "Sign-in failed after the account was made", "Being looked into"
        if "wants something" in d:
            return "Account form wants more", "Being looked into"
        system = re.search(r"\b(BrassRing|Eightfold|Amazon|Workday|SuccessFactors|Oracle)\b", d)
        return f"Account needed ({system.group(1) if system else 'sign-in'})", "Sign in or create the account"
    if "shows a notice" in d:
        return "AI or privacy notice", "Accepted for you (accept_notices); practice runs leave it"
    if "way on is" in d or "Acknowledge" in d:
        return "Privacy notice to accept", "Accepted for you (accept_notices)"
    if "cookie banner" in d:
        return "Cookie banner with no decline", "Choose in the banner (or turn on accept_cookies)"
    if "Something went wrong" in d:
        return "Site error (\"Something went wrong\")", "Being looked into"
    # (the site's error page where the posting should be, "Content missing", an empty page)
    if "site's own trouble" in d:
        return "Site error (the site's own page)", "Reload or open the posting later, then press Carry on"
    # steps that are the person's by the desk's rules (run 51: Circle K's and Taylor Morrison's assessments, Kforce's
    # screening, the State of Arizona's name and email sent first)
    if "take its assessment" in d:
        return "An assessment to take", "Take it, then press Carry on"
    if "tax credit screening" in d:
        return "A tax credit screening", "Fill it in, then press Carry on"
    if "name and email first" in d:
        return "Sends your name and email first", "Press its Apply yourself"
    if "Degree list" in d:
        return "Degree list without the profile's degree", "Choose the closest honest one"
    if "turned the desk" in d or "blocked" in d:
        return "Site blocks automated browsers", "Apply in your own browser"
    if "couldn't find the button" in d:
        return "No step button found", "Being looked into"
    if "didn't take your profile's answer" in d:
        return "A box refused the profile's answer", "Being looked into"
    if "didn't move on" in d:
        return "Step not saved", "Being looked into"
    if "question" in d:
        return "Questions only you can answer", "Answer them once; remembered"
    if "no application opened" in d:
        return "Apply opened no application", "Being looked into"
    if "asks about your past jobs" in d:
        return "Past jobs' details the profile lacks", "Add them to your profile once"
    if outcome == "crash":
        return "The check itself failed", "Being looked into"
    if outcome.startswith("needs_you"):
        return "Stopped (see the run)", "Being looked into"
    return outcome, ""


def handled(state: dict[str, dict[str, str]], detail: dict[str, dict[str, str]]) -> list[str]:
    """The employers where the accounts check took the test applicant all the way: to the review page, or filled
    up to the site's own last button (data/desk_handled.yaml, the desk's "Only where the desk goes all the way").
    Not one whose account is made as the person applies: that waits on their password."""
    said = detail.get("accounts") or {}
    return sorted((name for name, outcome in (state.get("accounts") or {}).items()
                   if why(outcome, said.get(name, ""))[0] == "Review page"
                   or why(outcome, said.get(name, ""))[0].startswith("Filled;")), key=str.casefold)


def refused_only(outcome: str, said: str) -> str:
    """Why the last run says nothing of the desk at an employer, or "": the site's bot check stopped it, or its search
    was refused or failed (Workday turning the check's machine away for weeks at a time, Dec 2026), or the site said to
    try again later (Oracle answering 403 to the check's machine as it asked for the emailed code, Dec 20 2026: the
    desk stops on the site's own words, try_later). --handled keeps such an employer as data/desk_handled.yaml lists
    it: a run that the site turned away is no step back."""
    if "bot_check" in outcome:
        return "the site's bot check"
    if outcome == "needs_you stuck" and re.search(r"\[try_later\b", said):
        return 'the site\'s own "try again later"'
    if outcome == "no postings" and "search failed" in said:
        return "a refused or failed search"
    return ""


def listed_handled(path: Path = HANDLED_FILE) -> list[str]:
    """data/desk_handled.yaml's employers, as written (none when it can't be read)."""
    import yaml  # (the server's own dependency: this script runs in its environment)
    try:
        names = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("employers") or []
    except (OSError, yaml.YAMLError, AttributeError):
        return []
    return [str(n) for n in names if n]


def handled_drift(now: list[str], listed: list[str], flipping: Iterable[str] = ()) -> list[str]:
    """data/desk_handled.yaml against the last run (the review of Oct 15): employers the accounts check now takes all
    the way that it doesn't list, and ones it lists that the last run didn't take there (a bot check or a site's
    error that night, or a real step back). Refreshed with --handled before a release, which leaves out the
    employers that flip (`flipping`, from the trend issue): those are said apart, and only when listed."""
    flips = {n.casefold() for n in flipping}
    went, have = {n.casefold() for n in now}, {n.casefold() for n in listed}
    new = [n for n in now if n.casefold() not in have and n.casefold() not in flips]
    not_now = [n for n in listed if n.casefold() not in went and n.casefold() not in flips]
    listed_flipping = [n for n in listed if n.casefold() in flips]
    out = []
    if new:
        out.append(f"desk_handled.yaml: {len(new)} all the way in the last run, not listed: {', '.join(new)}")
    if not_now:
        out.append(f"desk_handled.yaml: {len(not_now)} listed, not all the way in the last run: {', '.join(not_now)}")
    if listed_flipping:
        out.append(f"desk_handled.yaml: {len(listed_flipping)} listed that flip (--handled leaves them out): "
                   + ", ".join(listed_flipping))
    return out


def tables(state: dict[str, dict[str, str]], detail: dict[str, dict[str, str]]) -> str:
    """Markdown tables of where each employer stops: the chip list's (with the test account's column) and the
    Phoenix HR list's, as Where It Stands shows them, then the accounts check's employers neither has (another list's,
    checked with the test account only)."""
    accounts = state.get("accounts") or {}

    def account(name: str) -> str:
        if name not in accounts:
            return "—"
        return why(accounts[name], (detail.get("accounts") or {}).get(name, ""))[0]

    def doing(name: str, check: str) -> str:
        if accounts.get(name) == "ready":
            return "Save its password; it reaches the review page"
        if name in accounts:
            return why(accounts[name], (detail.get("accounts") or {}).get(name, ""))[1]
        return why(state[check][name], (detail.get(check) or {}).get(name, ""))[1]

    out = []
    for check, title in (("pipeline", "Chip employers (technician jobs)"), ("hr", "Phoenix-area employers (HR jobs)")):
        if not state.get(check):
            continue
        out += [f"### {title}", "", "| Employer | Practice run (no account) | With a test account | What you do |",
                "|---|---|---|---|"]
        for name in sorted(state[check], key=str.lower):
            where = why(state[check][name], (detail.get(check) or {}).get(name, ""))[0]
            out.append(f"| {name.replace('|', '/')} | {where} | {account(name)} | {doing(name, check)} |")
        out.append("")
    # the accounts check's other employers (a list no practice-run check covers: live_identity.LIST_ROLES' others, the
    # Las Vegas IT list's), so every employer it checks is in a table
    others = sorted((n for n in accounts if not any(n in (state.get(c) or {}) for c in ("pipeline", "hr"))),
                    key=str.lower)
    if others:
        out += ["### Other employers (with a test account only)", "",
                "| Employer | With a test account | What you do |", "|---|---|---|"]
        out += [f"| {name.replace('|', '/')} | {account(name)} | {doing(name, 'accounts')} |" for name in others]
        out.append("")
    return "\n".join(out)


# --- the last run's changes, sorted ---------------------------------------------------------

# (an employer gone from a check, "*no longer checked*", and a change with no detail are lines too: the review of Oct 15
# found both dropped)
_CHANGE = re.compile(r"^- (.+?): (?:`(.+?)`|\*new\*) \u2192 (?:`(.+?)`|\*no longer checked\*)(?: \(`(.*)`\))?\s*$")
# where a stop is a site's or the rules' doing, not the desk's: no fix of the desk's moves it on
_EXPECTED = re.compile(r"^(Bot check|CAPTCHA|No opening found|Site ended the application|"
                       r"Site blocks automated browsers|Site error|"
                       r"Account needed|Account form \(.+\) with a CAPTCHA|Account made as you apply|"
                       r"Cookie banner with no decline|AI or privacy notice|Privacy notice to accept|"
                       r"A skill you chose to take out)")
_FURTHER = {"ready", "needs_you your_submit"}  # as far as a run goes: the person's own Submit (or Apply) is next
_BROKEN = {"failed", "crash", "error", "empty"}  # (a pipeline's that broke; a search's that found nothing or failed)


def _check_of(heading: str) -> str:
    """A changes comment's heading as its check's short name."""
    h = heading.lower()
    return ("accounts" if "test identity" in h else "hr" if "(hr jobs)" in h else "finance" if "finance" in h
            else "pipeline" if "semiconductor" in h else "search" if "search" in h else h[:20])


def triage(comment: str) -> dict[str, list[str]]:
    """The last run's changes (live_compare.py's comment) in four lists: "better" (an employer got further),
    "expected" (it stops where a site or the product's rules stop it: a bot check, an account step a practice
    run never takes, a site's error, no openings), "added" (an employer new to a check, as far as the check goes:
    a list grown, a check widened, run 104's thirty-nine chip employers new to the search check), "gone" (one a check
    no longer has) and "look" (likely the desk's: the ones to read first). Each line: "<check>: <employer>: <old> ->
    <new>: <where it stops>"."""
    out: dict[str, list[str]] = {"look": [], "expected": [], "better": [], "added": [], "gone": []}
    check = ""
    for line in comment.splitlines():
        if line.startswith("**"):
            check = _check_of(line.strip("*"))
            continue
        m = _CHANGE.match(line)
        if not m:
            continue
        name, old, new, detail = m.group(1), m.group(2) or "new", m.group(3), m.group(4) or ""
        if new is None:  # (a list or a check that no longer has it)
            out["gone"].append(f"{check}: {name}: {old} -> no longer checked")
            continue
        where, _ = why(new, detail)
        said = f"{check}: {name}: {old} -> {new}: {where}"
        if old == "new" and new in (*_FURTHER, "works", "no search"):
            out["added"].append(said)
        elif new in _FURTHER or (old in _BROKEN and new not in _BROKEN):
            out["better"].append(said)
        elif _EXPECTED.match(where):
            out["expected"].append(said)
        else:
            out["look"].append(said)
    return out


# --- what needs a person: the digest ---------------------------------------------------------

DIGEST_HEADING = "**Needs a person**"
_WENT_BACK = re.compile(r"^\*\*Went backwards:\*\*.*$", re.M)
# a LIVE_INBOX line (live_smoke.report_inbox) whose inbox wouldn't let the test identity in: the desk's own words
# (mailbox.MailboxError's) or the IMAP server's
_REFUSED = re.compile(r"didn't accept the email app password|AUTHENTICATIONFAILED|authentication failed|"
                      r"invalid credentials|LOGIN failed", re.I)


def inbox_refusals(logs: Iterable[str]) -> list[str]:
    """The employers whose LIVE_INBOX line says the test inbox refused its login (each once), from run logs' text."""
    out: list[str] = []
    for text in logs:
        for line in text.splitlines():
            if not line.startswith("LIVE_INBOX "):
                continue
            try:
                report = json.loads(line[len("LIVE_INBOX "):])
            except ValueError:
                continue
            said = " ".join(str(report.get(k) or "") for k in ("mail_problem", "error")) if isinstance(report, dict) \
                else ""
            if _REFUSED.search(said) and (name := str(report.get("company") or "an employer")) not in out:
                out.append(name)
    return out


def digest(*, comment: str = "", unfinished: Iterable[str] = (), drift: Iterable[str] = (),
           probes: Iterable[str] = (), refused: Iterable[str] = (), run_url: str = "") -> str:
    """One comment for the nightly issue when something needs a person (A2, the review of Oct 18), else "" (a quiet
    night posts nothing): an employer that went backwards (the changes comment's own line), a check that didn't
    finish, an employer desk_handled.yaml lists out of "all the way" for two runs (handled_gone), the weekly probes'
    desk failures, and a test inbox that refused its login. (A Windows-only failure on main is the weekly flake
    report's: scripts/flake_rate.py; a new "Report:" issue is GitHub's own notification.)"""
    lines = []
    if m := _WENT_BACK.search(comment or ""):
        lines.append(m.group(0).replace("**Went backwards:**", "Went backwards:", 1))
    if names := [n for n in unfinished if n]:
        lines.append(f"A check didn't finish: {', '.join(names)} (its employers keep their last results; see its "
                     "job's log).")
    lines += list(drift)
    lines += [f"Weekly probes, the desk's failure: {said}" for said in probes]
    if names := list(refused):
        lines.append(f"The test inbox refused its login (LIVE_INBOX at {', '.join(names)}): its app password may "
                     "need renewing (scripts/TEST_IDENTITY.md).")
    if not lines:
        return ""
    head = DIGEST_HEADING + (f" ([run]({run_url}))" if run_url else "") + ":"
    return "\n".join([head, "", *(f"- {line}" for line in lines)]) + "\n"


def handled_gone(now: list[str], listed: list[str], trend: live_compare.Trend, runs: int = 2) -> list[str]:
    """desk_handled.yaml's drift that needs a person (the review of stop-codes, Oct 18): an employer it lists that the
    accounts check hasn't taken all the way in the last `runs` runs it was checked in (the trend, this run's included),
    not one that flips (--handled leaves those out: said by the summary, not here). An employer the run took all the
    way that the file doesn't list waits for the next refresh before a release: no one's needed for that."""
    went = {n.casefold() for n in now}
    flips = {n.casefold() for n in flippers(trend)}
    letters = {name.casefold(): said for name, said in (trend.letters.get("accounts") or {}).items()}
    gone = [n for n in listed if n.casefold() not in went and n.casefold() not in flips
            and len(seen := letters.get(n.casefold(), "").replace("-", "")) >= runs and "R" not in seen[-runs:]]
    return [f"desk_handled.yaml: {len(gone)} listed, not all the way in the accounts check's last {runs} runs: "
            + ", ".join(gone)] if gone else []


def digest_from(*, body: str = "", comment: str = "", trend_body: str = "", unfinished: str = "",
                logs: Iterable[str] = (), probes_dir: Path | None = None, run_url: str = "") -> str:
    """digest() from what the nightly's compare job (or the weekly probes' job) has at hand: the issue's new body and
    the changes comment live_compare.py wrote, the trend issue's new body, the checks that didn't finish (their names,
    space-separated), the checks' logs and the probes' folder. Nothing is fetched."""
    drift: list[str] = []
    state = (live_compare.read_state(body) or {}) if body else {}
    trend = live_compare.read_trend(trend_body) if trend_body else None
    if state.get("accounts") and trend is not None:
        drift = handled_gone(handled(state, details(body)), listed_handled(), trend)
    failures: list[str] = []
    if probes_dir is not None:
        try:
            failures = live_probes.failed(live_probes.read_results(probes_dir))
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as e:
            failures = [f"the probes' results can't be read ({e}): see the run's log"]
    return digest(comment=comment, unfinished=unfinished.split(), drift=drift, probes=failures,
                  refused=inbox_refusals(logs), run_url=run_url)


# --- a run's saved results ------------------------------------------------------------------

def records(where: Path) -> Iterator[dict[str, Any]]:
    """Every employer record in a run's saved results: a live-* artifact's zip or folder (its
    pipeline.json files, shards too)."""
    # (a --parallel run's own pipeline.json holds its groups' records: then theirs aren't read again)
    if where.is_file() and where.suffix == ".zip":
        with zipfile.ZipFile(where) as z:
            names = [n for n in z.namelist() if n.endswith("pipeline.json") and "/pipeline/" not in n]
            for name in ["pipeline.json"] if "pipeline.json" in names else names:
                yield from _listed(json.loads(z.read(name)))
        return
    paths = [where / "pipeline.json"] if (where / "pipeline.json").is_file() else \
        [p for p in sorted(where.rglob("pipeline.json")) if p.parent.name != "pipeline"]
    for path in paths:
        yield from _listed(json.loads(path.read_text(encoding="utf-8")))


def _listed(data: Any) -> list[dict[str, Any]]:
    return [r for r in (data if isinstance(data, list) else data.get("records", [])) if isinstance(r, dict)]


def steps(rec: dict[str, Any], log_lines: int = 6) -> str:
    """One employer's run: each round, and what the page showed when it ended."""
    posting = rec.get("posting") or {}
    out = [f"== {rec.get('company')}: {posting.get('title', '')}"]
    if "pay" in posting:  # (the posting's pay as the desk lists it: a record from before it was kept has none)
        out.append(f"  pay: {posting['pay'] or 'not listed'}")
    if rec.get("crash"):
        out.append(f"  crash: {rec['crash']}")
    for i, r in enumerate(rec.get("rounds") or []):
        code = f" [{r['code']}]" if r.get("code") else ""
        if isinstance(r.get("retried"), dict):  # (the site's error first, then the desk's try by itself: live_smoke)
            was = r["retried"]
            how = ("tried again after" if was.get("opened", True)
                   else f"retry called off ({was.get('called_off') or 'no reason said'}) after")
            out.append(f"  [{i}] {how} [{was.get('code') or ''}]: {str(was.get('reason') or '')[:300]}")
        out.append(f"  [{i}] {r.get('status')} {r.get('need') or ''}{code}: {str(r.get('reason') or '')[:400]}")
        out += [f"      log: {line[:200]}" for line in (r.get("log") or [])[-log_lines:]]
        out += [f"      to look at: {str(said)[:300]}" for said in r.get("look_at") or []]
        above = r.get("above") or []
        for i, q in enumerate(r.get("questions") or []):
            options = q.get("options") or []
            out.append(f"      Q: {str(q.get('label'))[:160]} ({q.get('kind')}) {options[:12]}"
                       + (f" error: {q['error']}" if q.get("error") else ""))
            if i < len(above) and above[i]:
                out.append(f"         above it: {above[i][-300:]}")
        for probe in r.get("pick_lists") or []:  # (live_smoke.pick_list_probe)
            out.append(f"      pick list: {json.dumps(probe)[:2500]}")
    final = rec.get("final_form") or {}
    if final:
        out.append(f"  page: {final.get('url', '')[:150]}")
        if final.get("errors"):
            out.append(f"  errors: {final['errors'][:6]}")
        if final.get("actions"):
            out.append(f"  buttons: {final['actions'][:40]}")
        for f in final.get("fields") or []:
            out.append(f"  box: {f}")
    for probe in rec.get("lists") or []:
        out.append(f"  list probe: {json.dumps(probe)[:1500]}")
    return "\n".join(out)


def sends(where: Path) -> str:
    """How many of a run's applications at their review page the desk would send by itself with "Submit for me" on, and
    what the others wait for the person to look at (review_check, each round's "look_at"), one line an employer. Its
    run never sends any. The holds of an application that reopened an earlier run's draft (its answers that night's)
    are listed apart."""
    held: dict[str, list[str]] = {}
    drafts: set[str] = set()
    ready = 0
    for rec in records(where):
        last = (rec.get("rounds") or [{}])[-1]
        if last.get("status") == "ready" and isinstance(last.get("look_at"), list):
            ready += 1
            if last["look_at"]:
                held[str(rec.get("company"))] = [str(said) for said in last["look_at"]]
                if rec.get("reopened_draft"):
                    drafts.add(str(rec.get("company")))
    if not ready:
        return "no application at its review page, or a run from before the desk looked them over"
    def lines(names: list[str]) -> list[str]:
        return [f"  {name}: {'; '.join(held[name])[:600]}" for name in names]

    apart = sorted(drafts)
    return "\n".join([f"{ready - len(held)} of {ready} at the review page would be sent by Submit for me",
                      *lines(sorted(set(held) - drafts)),
                      *([f"Held on a draft an earlier run left ({len(apart)}):", *lines(apart)] if apart else [])])


_PROBE_RUN = re.compile(r"(?:^|/)((?:reset|tailored)-[^/]+)/pipeline\.json$")


def probe_records(where: Path, wanted: list[str]) -> Iterator[tuple[str, dict[str, Any]]]:
    """The weekly probes' runs in a live-probes artifact (a zip or its folder): (the run's folder, e.g. reset-kla-1,
    its employer's record), for the employers named in `wanted` (any part of a name)."""
    found: list[tuple[str, Any]] = []
    if where.is_file() and where.suffix == ".zip":
        with zipfile.ZipFile(where) as z:
            found = [(m.group(1), json.loads(z.read(n))) for n in sorted(z.namelist()) if (m := _PROBE_RUN.search(n))]
    elif where.is_dir():
        found = [(p.parent.name, json.loads(p.read_text(encoding="utf-8")))
                 for p in sorted(where.rglob("pipeline.json"))
                 if _PROBE_RUN.search(p.relative_to(where).as_posix())]
    for run, data in found:
        for rec in _listed(data):
            if any(w in str(rec.get("company", "")).lower() for w in wanted):
                yield run, rec


LIVE_FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "live"


def import_fixtures(where: Path, wanted: list[str], into: Path = LIVE_FIXTURES, replace: bool = False) -> list[str]:
    """The scrubbed pages in a run's fixtures/ folders (a zip or a folder, its groups' too) copied into the
    tests' live fixtures: each one's files (<name>.html, its frames, <name>.expect.json, and <name>.decision.json:
    what the desk decided there, which test_live_fixtures.py decides again). A fixture already there is left as it is
    unless `replace`: then its files are the run's alone (none left of the page it had, a frame or a decision the
    new capture hasn't), which is how a change to what the desk decides on a page is accepted. The names copied."""
    files: dict[str, bytes] = {}
    if where.is_file() and where.suffix == ".zip":
        with zipfile.ZipFile(where) as z:
            for n in z.namelist():
                if "/fixtures/" in f"/{n}" and not n.endswith("/"):
                    files.setdefault(Path(n).name, z.read(n))
    else:
        for path in sorted(where.rglob("fixtures/*")):
            if path.is_file():
                files.setdefault(path.name, path.read_bytes())
    names = sorted({n.split(".", 1)[0] for n in files if n.endswith(".expect.json")})
    names = [n for n in names if not wanted or any(w in n for w in wanted)]
    copied = []
    into.mkdir(parents=True, exist_ok=True)
    for name in names:
        if (into / f"{name}.expect.json").exists() and not replace:
            continue
        for old in into.glob(f"{name}.*"):
            old.unlink()
        for fname, data in files.items():
            if fname.split(".", 1)[0] == name:
                (into / fname).write_bytes(data)
        copied.append(name)
    return copied


# a job system's middle time this many times an earlier run's is said (the review of Oct 15): the factor the nightly's
# comment says an employer's own slower by (live_compare.slower)
SLOWER = live_compare.SLOWER
SLOWER_FLOOR = 30  # seconds: a system that took less than this in the middle isn't said, however much slower


def reached_review(recs: list[dict[str, Any]], folder: Path | None = None) -> list[dict[str, Any]]:
    """The records that truly reached their review page: the last round ready, and (with the run's saved pages in
    `folder`) not a posting's own page or a sign-up box called ready (live_audit.not_applications). A run stopped at
    a bot check or a refusal took no application's time."""
    ready = [r for r in recs if (r.get("rounds") or [{}])[-1].get("status") == "ready"]
    if folder is None:
        return ready
    by_name = {str(r.get("company")): r for r in ready}
    false = {name for name, _ in live_audit.not_applications("timing", by_name, folder)}
    return [r for r in ready if str(r.get("company")) not in false]


def timing(recs: list[dict[str, Any]], slowest: int = 5, earlier: list[dict[str, Any]] | None = None,
           folder: Path | None = None, earlier_folder: Path | None = None) -> list[str]:
    """How long each job system's employers took in a run (the seconds each record keeps): the middle and the 90th
    percentile, and the rounds, per system, of the runs that reached their review page (reached_review), with the
    middle of where their passes spent it (each round's "parts"); then the slowest employers. The review of Oct 15:
    the time was recorded and never summarised, so a site growing slower showed nowhere. With `earlier` (a run of the
    week before, say), a system whose middle is SLOWER times that run's, and SLOWER_FLOOR seconds or more, says so."""
    from job_apply import tally
    from job_apply.ats import detect_ats

    def system(r: dict[str, Any]) -> str:
        rounds = r.get("rounds") or []
        url = (rounds[-1].get("url") if rounds else None) or (r.get("posting") or {}).get("url")
        return detect_ats(url) if url else "unknown"

    def pct(values: list[float], q: float) -> float:
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]

    def middles(of: list[dict[str, Any]]) -> dict[str, float]:
        grouped: dict[str, list[float]] = {}
        for r in of:
            if isinstance(r.get("seconds"), (int, float)):
                grouped.setdefault(system(r), []).append(float(r["seconds"]))
        return {name: pct(secs, 0.5) for name, secs in grouped.items()}

    def parts(r: dict[str, Any]) -> dict[str, float]:
        """A record's seconds by part, its rounds added together."""
        out: dict[str, float] = {}
        for rnd in r.get("rounds") or []:
            for key, value in (rnd.get("parts") or {}).items():
                if key in tally.PARTS and isinstance(value, (int, float)):
                    out[key] = out.get(key, 0.0) + value
        return out

    timed = [r for r in recs if isinstance(r.get("seconds"), (int, float))]
    by: dict[str, list[dict[str, Any]]] = {}
    for r in reached_review(timed, folder):
        by.setdefault(system(r), []).append(r)
    before = middles(reached_review(earlier, earlier_folder)) if earlier is not None else {}
    out = []
    for name, group in sorted(by.items(), key=lambda kv: -pct([r["seconds"] for r in kv[1]], 0.5)):
        secs = [float(r["seconds"]) for r in group]
        rounds = [len(r.get("rounds") or []) for r in group]
        middle, was = pct(secs, 0.5), before.get(name)
        slower = (f" (was {was:.0f} s: {middle / was:.1f}x slower)"
                  if was and middle >= SLOWER_FLOOR and middle >= SLOWER * was else "")
        out.append(f"{name}: {len(group)} employer(s), {middle:.0f} s middle, {pct(secs, 0.9):.0f} s at 90%, "
                   f"{pct([float(x) for x in rounds], 0.5):.0f} round(s) middle{slower}")
        spent = [p for r in group if (p := parts(r))]
        if spent:
            middle_of = {key: pct([p.get(key, 0.0) for p in spent], 0.5) for key in tally.PARTS}
            out.append(f"  {name}'s parts, each in the middle: "
                       + ", ".join(f"{key} {s:.1f} s" for key, s in middle_of.items() if s >= 0.05))
    if timed:
        out.append("(a job system's times are of the runs that reached their review page only)")
        out.append("slowest: " + ", ".join(f"{r.get('company')} ({float(r['seconds']):.0f} s)"
                                            for r in sorted(timed, key=lambda r: -float(r["seconds"]))[:slowest]))
    return out


# --- Sundays' awkward profile against the plain one (the design of Oct 18, A7) ---------------------------------------

def _as_folder(where: Path, stack: contextlib.ExitStack) -> Path:
    """A run's artifact as a folder: a zip unpacked into a temporary one (the values audit reads its saved pages)."""
    if where.is_file() and where.suffix == ".zip":
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="shape-")))
        with zipfile.ZipFile(where) as z:
            z.extractall(folder)  # (zipfile keeps every name inside the folder)
        return folder
    return where


def at_review(rec: dict[str, Any]) -> bool:
    """The employer's last round reached the review page (as live_audit.review_pages and live_smoke.stopped_short)."""
    rounds = rec.get("rounds") or []
    return bool(rounds) and rounds[-1].get("status") == "ready"


def stopped_at(rec: dict[str, Any]) -> str:
    """Where an employer's run ended, in a few words: its last round's status, need and reason, or its crash."""
    if rec.get("crash"):
        return f"crash: {str(rec['crash'])[:160]}"
    rounds = rec.get("rounds") or []
    if not rounds:
        return str(rec.get("note") or "no rounds")[:160]
    last = rounds[-1]
    said = " ".join(str(last[k]) for k in ("status", "need") if last.get(k))
    reason = " ".join(str(last.get("reason") or "").split())[:160]
    return f"{said}: {reason}" if reason else said


def _values_warned(recs: dict[str, dict[str, Any]], folder: Path) -> dict[str, list[str]]:
    """Each employer's values-audit warnings (live_audit.page_findings, against the profile its record noted), without
    the employer's name in front."""
    out: dict[str, list[str]] = {}
    for name, rec, page in live_audit.review_pages(recs, folder):
        text = live_audit.page_text(page.read_text(encoding="utf-8", errors="replace"))
        out[name] = [said[len(name) + 2:] for said in live_audit.page_findings(name, text, rec["profile"])]
    return out


def compare_shapes(plain: Path, awkward: Path) -> list[str] | None:
    """The awkward-profile check against the plain one of the same run (two live_smoke.py --pipeline artifacts, zips
    or folders): how many employers each took to the review page; the employers where the awkward profile got less
    far (the plain one reached the review page, it didn't), or wasn't checked; the ones where it got further; and the
    values audit's warnings only the awkward profile drew at an employer (one the plain profile drew there too is
    the site's or the tenant's, not the shape's). None when either holds no employer's record."""
    with contextlib.ExitStack() as stack:
        plain_dir, awkward_dir = _as_folder(plain, stack), _as_folder(awkward, stack)
        plains = {str(r.get("company")): r for r in records(plain_dir)}
        awkwards = {str(r.get("company")): r for r in records(awkward_dir)}
        if not plains or not awkwards:
            return None
        plain_warned, awkward_warned = _values_warned(plains, plain_dir), _values_warned(awkwards, awkward_dir)
    reached = {name for name, rec in plains.items() if at_review(rec)}
    reached_awkward = {name for name, rec in awkwards.items() if at_review(rec)}
    less = sorted(n for n in reached if n in awkwards and n not in reached_awkward)
    unchecked = sorted(n for n in plains if n not in awkwards)
    further = sorted(n for n in reached_awkward if n in plains and n not in reached)
    only = {name: [w for w in warned if w not in plain_warned.get(name, [])]
            for name, warned in sorted(awkward_warned.items())}
    only = {name: warned for name, warned in only.items() if warned}
    out = [f"shapes: the plain profile reached the review page at {len(reached)} of {len(plains)} employers, the "
           f"awkward one at {len(reached_awkward)} of {len(awkwards)}"]
    out.append(f"less far with the awkward profile: {len(less)}")
    out += [f"  {name}: plain at the review page; awkward {stopped_at(awkwards[name])}" for name in less]
    if unchecked:
        out.append(f"not checked with the awkward profile: {len(unchecked)}: {', '.join(unchecked)}")
    if further:
        out.append(f"further with the awkward profile: {len(further)}")
        out += [f"  {name}: awkward at the review page; plain {stopped_at(plains[name])}" for name in further]
    out.append(f"values audit warned only for the awkward profile: {sum(len(w) for w in only.values())}")
    out += [f"  {name}: {said}" for name, warned in only.items() for said in warned]
    return out


def compare_platforms(linux: Path, windows: Path) -> list[str] | None:
    """The Windows pipeline check against the Linux one of the same run (two live_smoke.py --pipeline artifacts, zips
    or folders): how many employers each took to the review page; the employers where Windows got less far (Linux
    reached the review page, it didn't), or wasn't checked; and the ones where it got further. None when either holds
    no employer's record. A site answers two machines differently now and then: one night's difference is noise."""
    with contextlib.ExitStack() as stack:
        first = {str(r.get("company")): r for r in records(_as_folder(linux, stack))}
        second = {str(r.get("company")): r for r in records(_as_folder(windows, stack))}
    if not first or not second:
        return None
    reached = {name for name, rec in first.items() if at_review(rec)}
    reached_too = {name for name, rec in second.items() if at_review(rec)}
    less = sorted(n for n in reached if n in second and n not in reached_too)
    unchecked = sorted(n for n in first if n not in second)
    further = sorted(n for n in reached_too if n in first and n not in reached)
    out = [f"platforms: Linux reached the review page at {len(reached)} of {len(first)} employers, Windows at "
           f"{len(reached_too)} of {len(second)}"]
    out.append(f"less far on Windows: {len(less)}")
    out += [f"  {name}: Linux at the review page; Windows {stopped_at(second[name])}" for name in less]
    if unchecked:
        out.append(f"not checked on Windows: {len(unchecked)}: {', '.join(unchecked)}")
    if further:
        out.append(f"further on Windows: {len(further)}")
        out += [f"  {name}: Windows at the review page; Linux {stopped_at(first[name])}" for name in further]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--issue-file", help="a saved copy of the issue (its API JSON), instead of fetching it")
    ap.add_argument("--check", choices=CHECKS, help="one line per employer of this check")
    ap.add_argument("--changes", action="store_true", help="the last run's changes (the issue's last comment)")
    ap.add_argument("--tables", action="store_true", help="Where It Stands' employer tables, in markdown")
    ap.add_argument("--handled", action="store_true",
                    help="the employers the accounts check took all the way, for data/desk_handled.yaml (less the ones "
                    "that flip in the accounts or pipeline check: each said on stderr)")
    ap.add_argument("--trend", type=int, nargs="?", const=live_compare.TREND_SHOWN, metavar="N",
                    help=f"the last N runs (default {live_compare.TREND_SHOWN}), newest first, from the trend issue; "
                    "and the employers that flip")
    ap.add_argument("--trend-file", help="with --trend or --handled: a saved copy of the trend issue (its API JSON), "
                    "instead of fetching it")
    ap.add_argument("--artifacts", type=Path, help="a run's live-* artifact (zip or unzipped folder)")
    ap.add_argument("--companies", default="",
                    help="with --artifacts or --import-fixtures: these employers only (comma-separated)")
    ap.add_argument("--sends", type=Path, help="a run's artifact: how many of its applications at the review page "
                    "Submit for me would send, and what the others wait for the person to look at")
    ap.add_argument("--import-fixtures", type=Path,
                    help="a run's artifact: copy its scrubbed stop pages into the tests")
    ap.add_argument("--replace", action="store_true", help="with --import-fixtures: replace fixtures already there")
    ap.add_argument("--timing", type=Path, help="a run's artifact: the time each job system's employers took")
    ap.add_argument("--against", type=Path, help="with --timing: an earlier run's artifact (a week before: artifacts "
                    "are kept 7 days); a job system twice as slow as there says so")
    ap.add_argument("--probes", type=Path, help="a run's live-probes artifact (zip or folder): the weekly probes' "
                    "results; with --companies, those employers' runs step by step too")
    ap.add_argument("--digest", action="store_true",
                    help="what needs a person, as one comment for the nightly issue, from the files below (nothing "
                    "printed on a quiet night): the workflow posts it only when there's something")
    ap.add_argument("--body-file", type=Path, help="with --digest: the issue's new body (live_compare's body.md)")
    ap.add_argument("--comment-file", type=Path, help="with --digest: the changes comment (live_compare's comment.md)")
    ap.add_argument("--trend-body", type=Path, help="with --digest: the trend issue's new body (trend.md)")
    ap.add_argument("--unfinished", default="", help="with --digest: the checks that didn't finish (space-separated)")
    ap.add_argument("--logs", type=Path, nargs="*", default=[], help="with --digest: the checks' run.log files")
    ap.add_argument("--run-url", default="", help="with --digest: the run's address")
    ap.add_argument("--compare-shapes", type=Path, nargs=2, metavar=("PLAIN", "AWKWARD"),
                    help="the plain pipeline check's artifact and Sundays' awkward-profile check's (zips or folders): "
                    "where the awkward profile got less far, and the values audit's warnings only it drew")
    ap.add_argument("--compare-platforms", type=Path, nargs=2, metavar=("LINUX", "WINDOWS"),
                    help="the Linux pipeline check's artifact and the Windows check's (zips or folders): where Windows "
                    "got less far")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # (Windows' console is cp1252: a pay's "≈" and "–" are replaced, not fatal)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")
    if args.digest:
        def text(path: Path | None) -> str:  # (a file a run didn't write: nothing)
            return path.read_text(encoding="utf-8") if path is not None and path.is_file() else ""

        said = digest_from(body=text(args.body_file), comment=text(args.comment_file), trend_body=text(args.trend_body),
                           unfinished=args.unfinished, logs=[text(p) for p in args.logs], probes_dir=args.probes,
                           run_url=args.run_url)
        print(said, end="")
        return 0
    if args.sends:
        try:
            print(sends(args.sends))
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            print(f"the run's results can't be read: {e}", file=sys.stderr)
            return 1
        return 0
    if args.compare_platforms:
        try:
            lines = compare_platforms(*args.compare_platforms)
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            print(f"the platforms' results can't be read: {e}", file=sys.stderr)
            return 1
        if lines is None:
            print("nothing to compare: an artifact holds no employer's record (did its check run?)", file=sys.stderr)
            return 1
        print("\n".join(lines))
        return 0
    if args.compare_shapes:
        try:
            lines = compare_shapes(*args.compare_shapes)
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            print(f"the shapes' results can't be read: {e}", file=sys.stderr)
            return 1
        if lines is None:
            print("nothing to compare: an artifact holds no employer's record (did its check run?)", file=sys.stderr)
            return 1
        print("\n".join(lines))
        return 0
    if args.probes:
        try:
            results = live_probes.read_results(args.probes)
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            print(f"the probes' results can't be read: {e}", file=sys.stderr)
            return 1
        for line in live_probes.summary_lines(results):
            print(line)
        wanted = [w.strip().lower() for w in args.companies.split(",") if w.strip()]
        for run, rec in probe_records(args.probes, wanted) if wanted else ():
            print(f"-- {run}")
            print(steps(rec))
        return 0
    if args.trend is not None:
        try:
            trend = load_trend(args.trend_file, offline=bool(args.issue_file))
        except NoTrend as e:
            print(f"the trend issue can't be read: {e}", file=sys.stderr)
            return 1
        for line in trend_lines(trend, args.trend):
            print(line)
        return 0
    if args.timing:
        with contextlib.ExitStack() as stack:  # (the saved pages say which "ready" runs were no application's)
            for line in timing(list(records(args.timing)), folder=_as_folder(args.timing, stack),
                               earlier=list(records(args.against)) if args.against else None,
                               earlier_folder=_as_folder(args.against, stack) if args.against else None):
                print(line)
        return 0
    if args.import_fixtures:
        wanted = [re.sub(r"[^a-z0-9]+", "-", w.strip().lower()).strip("-") for w in args.companies.split(",")
                  if w.strip()]
        for name in import_fixtures(args.import_fixtures, wanted, replace=args.replace):
            print(name)
        return 0
    if args.artifacts:
        wanted = [w.strip().lower() for w in args.companies.split(",") if w.strip()]
        chosen = {str(r.get("company")): r for r in records(args.artifacts)
                  if not wanted or any(w in str(r.get("company", "")).lower() for w in wanted)}
        for rec in chosen.values():
            print(steps(rec))
        if args.artifacts.is_dir():  # (the review pages' values against the profile's: live_audit.py)
            for line in live_audit.values_findings("values", chosen, args.artifacts):
                print(line)
        return 0
    if args.changes:
        sorted_ = triage(last_comment())
        for key, title in (("look", "Look at (likely the desk's)"), ("expected", "Expected (a site's or the rules')"),
                           ("better", "Better"), ("added", "Added (new to a check, as far as it goes)"),
                           ("gone", "Gone (no longer checked)")):
            print(f"{title}: {len(sorted_[key])}")
            for said in sorted_[key]:
                print(f"  {said}")
        return 0
    body = issue_body(args.issue_file)
    state = live_compare.read_state(body) or {}
    if args.handled:
        names = handled(state, details(body))
        try:  # (an employer that flips gets there some nights only: the desk can't count on it)
            flip = flippers(load_trend(args.trend_file, offline=bool(args.issue_file)))
        except NoTrend as e:
            print(f"warning: the trend issue isn't available ({e}): the employers that flip aren't left out",
                  file=sys.stderr)
            flip = {}
        for name in names:
            if name in flip:
                print(f"left out: {name} (flips: {flip[name]})", file=sys.stderr)
        kept = []
        reasons, outcomes = details(body).get("accounts") or {}, state.get("accounts") or {}
        for name in listed_handled(HANDLED_FILE):
            if name not in names and name in outcomes and (met := refused_only(outcomes[name], reasons.get(name, ""))):
                kept.append(name)
                print(f"kept: {name} (listed; the last run met only {met})", file=sys.stderr)
        for name in kept:  # (one kept that flips goes too, and says so)
            if name in flip:
                print(f"left out: {name} (flips: {flip[name]})", file=sys.stderr)
        names = sorted({*names, *kept}, key=str.casefold)
        quoted = [json.dumps(n) for n in names if n not in flip]  # (any name, quoted: YAML reads "No" as false)
        print("employers:\n" + "\n".join(f"  - {n}" for n in quoted))
    elif args.tables:
        print(tables(state, details(body)))
    elif args.check:
        print(per_employer(args.check, state, details(body)))
    else:
        m = re.search(r"Last checked: (.+?) · \[run\]\((.+?)\)", body)
        if m:
            print(f"last run: {m.group(1)}  {m.group(2)}")
        print(counted(state))
        for check, name, date in live_compare.still_back(state, live_compare.read_reached(body)):
            print(f"still back: {name} ({check}; last there {date})")
        if state.get("accounts"):
            try:  # (as --handled leaves them out; without the trend issue, as before)
                flip = flippers(load_trend(args.trend_file, offline=bool(args.issue_file)))
            except NoTrend:
                flip = {}
            for line in handled_drift(handled(state, details(body)), listed_handled(), flip):
                print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

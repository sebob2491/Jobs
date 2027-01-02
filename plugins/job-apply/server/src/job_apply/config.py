"""Paths, the applicant profile, settings and secrets.

Everything personal lives under JOB_APPLY_HOME (default ~/.job-apply), never in
the plugin directory, so updating or reinstalling the plugin can't lose it.
"""

from __future__ import annotations

import contextlib
import copy
import difflib
import json
import os
import re
import time
import shutil
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any, TypeVar
from urllib.parse import urlparse
from urllib.request import url2pathname

import yaml

from .systems import SYSTEMS

PACKAGE_DIR = Path(__file__).resolve().parent


def _plugin_root(env: str | None) -> Path:
    """The plugin's folder: CLAUDE_PLUGIN_ROOT when set (an installed copy can be pointed back
    that way), else the folder that holds server/src/job_apply. A value still reading
    "${CLAUDE_PLUGIN_ROOT}" is a host that didn't expand it (Claude Desktop's Code tab), and
    taking it made the profile template and the employer list unfindable."""
    if env and "${" not in env:
        return Path(env)
    return PACKAGE_DIR.parents[2]


# PyYAML's C reader where it has one (its wheels do, Windows' too): 7 to 13 times faster than its Python one, which
# the desk spent most of each poll in (Dec 23)
_YAML_LOADER: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_yaml(source: Any) -> Any:
    """`yaml.safe_load` with the C reader where there is one, for the files that ship with the desk (and its list
    updates). Never for the person's own, which `yaml.safe_load` reads: the C one takes texts the Python one refuses (a
    tab after a colon, a "?" in a `{...}` entry), and the desk's editors of those files use the Python one, so such a
    file read but couldn't be edited, and the next save lost its comments. What the C one refuses is read again with
    the Python one: the two differ at times on the line a typo is on, and on half a character pair the C one raises an
    error of another kind."""
    try:
        return yaml.load(source, Loader=_YAML_LOADER)
    except (yaml.YAMLError, UnicodeError):
        if hasattr(source, "seek"):  # (a stream is read again from its start)
            source.seek(0)
        return yaml.load(source, Loader=yaml.SafeLoader)


_T = TypeVar("_T")
# What was read from a file, by (what, its path): (the file as it was, the answer)
_READ: dict[tuple[str, str], tuple[Any, Any]] = {}


def _read_once(what: str, path: Path, read: Callable[[], _T], by_bytes: bool = False) -> _T:
    """`read`'s answer, kept until the file changes: its modified time, size and number, or, for a file the person
    edits (`by_bytes`), its bytes, since a hand edit can leave the size and the time alike. A read that raises is never
    kept, nor one of a file that can't be looked at. The answer is the one kept: a caller that hands it on copies it."""
    state: Any
    try:
        if by_bytes:
            state = path.read_bytes()
        else:
            st = path.stat()
            state = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return read()
    kept = _READ.get((what, str(path)))
    if kept is not None and kept[0] == state:
        return kept[1]
    out = read()
    _READ[(what, str(path))] = (state, out)  # (looked at before the read: a change in between is read next time)
    return out


def file_sha256(path: Path) -> str:
    """A file's SHA-256, read again only once the file changes."""
    import hashlib

    return _read_once("sha256", path, lambda: hashlib.sha256(path.read_bytes()).hexdigest())


PLUGIN_ROOT = _plugin_root(os.environ.get("CLAUDE_PLUGIN_ROOT"))
TEMPLATE_PROFILE = PLUGIN_ROOT / "templates" / "profile.example.yaml"

# Platforms whose user agreements prohibit automated use. The plugin fills the
# form, but the person clicks the final button themselves.
HUMAN_SUBMIT_ONLY = {"linkedin", "indeed"}

# Answer patterns from templates before 0.3.61, each with the template's pattern now. The old
# ones also answered the opposite question: the "Yes" for "willing to take a drug test?" went
# to "Have you ever failed one?". A profile still holding one word for word reads as the new one.
RETIRED_ANSWER_PATTERNS = {
    "clean ?room": r"^(?!.*\b(how (many|long|much)|years?|describe|explain|list)\b).*clean ?room",
    "lift .*(25|35|50) ?(lb|pound)": r"lift .*\b(25|35|50) ?(lb|pound)",
    "background check|drug (test|screen)":
        r"^(?!.*\b(fail\w*|refus\w*|positive|convict\w*|felon\w*|misdemeanor\w*|arrest\w*|guilty|crimes?|charge[sd]?|"
        r"offen[cs]es?|anything|prevent\w*|concerns?|issues?|problems?)\b)(?!.*\bcriminal (record|histor))"
        r".*(background (check|screen|investigation)|drug (test|screen))",
    "relatives?|family members?.*(employ|work)":
        r"^(?!relative\W).*(\b(relatives?|family members?)\b(.{0,60}\b(employ|work)| (at|in|with)\b)"
        r"|\b(employ|work).{0,60}\b(relatives?|family members?)\b)",
    "non-?compete|non-?solicit":
        r"^(?!.*\b(willing|agree|accept\w*|comply|abide|open to)\b)"
        r".*(\b(bound|subject|party|signed|have|has|currently|existing|restrict\w*)\b.{0,60}non-?(compete|solicit)"
        r"|non-?(compete|solicit).{0,80}\b(currently|in effect|restrict\w*|prevent\w*|bound|subject)\b)",
    "credit (check|history|report)":
        r"^(?!.*\b(ever|bankrupt\w*|delinquen\w*|default\w*|judgments?|liens?|collections?|negative|derogatory|"
        r"anything|explain|describe|issues?|problems?)\b).*credit (check|history|report)",
    "(employed|worked) (by|for) (a|any) .*government": r"^(?!.*\bcontract).*(employed|"
                                                       r"worked) (by|for) (a|any) .*government",
}


def _current_answer_patterns(data: dict[str, Any]) -> None:
    """Swap an older template's answer pattern for the template's own now, in memory only (the
    file is the person's). A pattern they wrote or changed is left alone."""
    answers = data.get("answers")
    if not isinstance(answers, list):
        return
    for item in answers:
        if isinstance(item, dict) and isinstance(item.get("match"), str):
            item["match"] = RETIRED_ANSWER_PATTERNS.get(item["match"], item["match"])


def plugin_version() -> str:
    """The plugin's version from its manifest, for the person to tell an update arrived."""
    try:
        return str(json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


USUAL_HOME = "~/.job-apply"  # the folder of the first person here; another's is JOB_APPLY_HOME's, often beside it


def home() -> Path:
    return Path(os.environ.get("JOB_APPLY_HOME", USUAL_HOME)).expanduser()


def _usual_home() -> Path:
    return Path(USUAL_HOME).expanduser()


# Macs and Windows take a folder's name in any case of letters (.Job-Apply is .job-apply there)
NAMES_ANY_CASE = sys.platform in ("darwin", "win32")


def _inside(path: PurePath, folder: PurePath) -> PurePath | None:
    """Where in `folder` `path` is, as the two are written (on a Mac and Windows in any case of letters; on Windows with
    either slash, and with the \\\\?\\ a long path may begin with); None outside it."""
    flavour = type(path)
    plain = [flavour(re.sub(r"^\\\\\?\\(?=[A-Za-z]:)", "", str(p))).parts for p in (path, folder)]
    any_case = NAMES_ANY_CASE or issubclass(flavour, PureWindowsPath)
    mine, theirs = ([part.casefold() if any_case else part for part in parts] for parts in plain)
    if mine[:len(theirs)] != theirs:
        return None
    return flavour(*plain[0][len(theirs):])


def _spellings(path: Path) -> list[Path]:
    """`path` as written, without its `..`s, and where its links lead."""
    written = Path(os.path.abspath(path))
    try:
        return [written, path.resolve()]
    except (OSError, RuntimeError):  # (a loop of links)
        return [written]


def _same(folder: Path, other: Path) -> bool:
    """Are the two one folder, however each is written or linked?"""
    return any(_inside(a, b) == Path() for a in _spellings(folder) for b in _spellings(other))


def _desk_folders() -> list[Path]:
    """The desk folders in this home folder: the usual one and each other ~/.job-apply..., each with a profile in it."""
    usual = _usual_home()
    found = [usual] if (usual / "profile.yaml").is_file() else []
    try:
        for each in os.scandir(usual.parent):
            if each.name.lower().startswith(usual.name) and each.name != usual.name \
                    and (usual.parent / each.name / "profile.yaml").is_file():
                found.append(usual.parent / each.name)
    except OSError:
        pass
    return found


# A path _never_anothers refused is a name under this one, in the desk's own folder, with no file at it; said in words
_REFUSED = "not in this folder"
ANOTHERS = "that file is in another desk's folder: pick it again"


def anothers_file(path: Path) -> bool:
    """Is `path` what expand() gives for a file in another desk's folder?"""
    return _inside(path, home() / _REFUSED) is not None


def file_gone(slot: str, path: Path) -> str:
    """The profile's line for documents.<slot> whose file isn't there (desk.html's profileField puts it into words)."""
    return f"documents.{slot} ({ANOTHERS if anothers_file(path) else f'file not found: {path}'})"


def _never_anothers(path: Path, template: bool) -> Path:
    """`path`, but never a file in another person's desk folder: one here (~/.job-apply...), or any folder above it
    that holds a profile.yaml and an applications folder. A profile made from the template names
    ~/.job-apply/resume.pdf, which in a second person's folder (kept anywhere) is the first one's resume: that line
    alone (`template`) is read as this folder's own resume.pdf. Any other path into another's folder, and an own one
    that only links there, is a name with no file at it, so the desk says it isn't there rather than use another
    file."""
    own = home()
    others = [each for each in _desk_folders() if not _same(each, own)]
    theirs = [f for each in others for f in _spellings(each)]

    def anothers(where: Path) -> PurePath | None:
        for spelled in _spellings(where):
            for folder in spelled.parents:  # (the nearest first: this desk's own ends the walk)
                if _same(folder, own):
                    break
                if any(_inside(folder, each) == Path() for each in theirs) \
                        or (folder / "profile.yaml").is_file() and (folder / "applications").is_dir():
                    return _inside(spelled, folder)
        return None

    if template and any(_same(each, _usual_home()) for each in others):
        path = own / "resume.pdf"
    within = anothers(path)
    return path if within is None else own / _REFUSED / within


def own_file(url: str) -> bool:
    """A file: link into the desk's own folder (~/.job-apply: its settings, saved pages, the tracker, secrets), or into
    that of anyone else who uses the desk here.
    Never opened as a page or read as a posting, which would save its text where Claude reads it. In every
    spelling the browser opens: file:///home/x/..., file:/home/x/..., file:home/x/... and file://C:/Users/x/...
    (the review of 0.3.174: the last three got past a check for "file://" alone)."""
    if not url.strip().lower().startswith("file:"):
        return False
    try:
        parsed = urlparse(url.strip())
        path = parsed.path if parsed.path.startswith("/") else "/" + parsed.path
        if re.fullmatch(r"[A-Za-z]:", parsed.netloc):  # file://C:/Users/... (the drive read as the host)
            path = f"/{parsed.netloc}{path}"
        where = Path(url2pathname(path)).resolve()
        return any(_inside(where, folder.resolve()) is not None
                   for folder in [home(), _usual_home(), *_desk_folders()])
    except (OSError, ValueError):
        return True


def profile_path() -> Path:
    return home() / "profile.yaml"


def secrets_path() -> Path:
    return home() / "secrets.yaml"


def db_path() -> Path:
    return home() / "tracker.db"


def by_place_path() -> Path:
    """A few hours' keep of what an hourly employer's site answered by place (search._Keep)."""
    return home() / "by_place_kept.json"


def site_facts_path() -> Path:
    """What sites have said about asking them by place, kept a week (search._Facts)."""
    return home() / "site_facts.json"


def postings_kept_path() -> Path:
    """The folder of posting texts kept a week, one file each (recommend._Postings)."""
    return home() / "postings_kept"


def answers_path() -> Path:
    """Answers given in the Job Desk, kept apart so profile.yaml (and its comments) is never rewritten."""
    return home() / "answers.yaml"


def browser_profile_dir() -> Path:
    return home() / "browser"


def applications_dir() -> Path:
    return home() / "applications"


def _from_home(folder: Path) -> str:
    """`folder` as a profile's line names it: from the home folder (~/...) where it's in it, else the whole path."""
    written = Path(os.path.abspath(folder))
    within = _inside(written, Path(os.path.abspath(Path("~").expanduser())))
    return written.as_posix() if within is None else (PurePosixPath("~") / within.as_posix()).as_posix()


def template_resume(folder: Path) -> str:
    """The template's documents.resume in `folder`'s profile, as its line says it: every folder but the usual one names
    its own file."""
    if _same(folder, _usual_home()):
        return f"{USUAL_HOME}/resume.pdf"
    named = f"{_from_home(folder)}/resume.pdf"
    return named if re.fullmatch(r"~/[\w./-]+", named) else json.dumps(named, ensure_ascii=False)


def ensure_home() -> Path:
    """The desk's folder, made if it isn't there, with its applications folder and, where there's no profile, the
    template. All of one folder, asked once: asked at each step, a folder that changed between two of them (a test's
    next home, set while a thread of the last test was here) had the template written over its profile."""
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    (h / "applications").mkdir(exist_ok=True)
    profile = h / "profile.yaml"
    if not profile.exists() and TEMPLATE_PROFILE.exists():
        if (resume := template_resume(h)) == template_resume(_usual_home()):
            shutil.copy(TEMPLATE_PROFILE, profile)
        else:  # (the template names the usual folder: this one names its own)
            words = TEMPLATE_PROFILE.read_bytes().decode("utf-8")
            before, line, after = words.partition(f"resume: {template_resume(_usual_home())}")
            own = f"{_from_home(h)}/"
            before, after = (part.replace(f"{USUAL_HOME}/", own) for part in (before, after))
            profile.write_bytes((before + (f"resume: {resume}" if line else "") + after).encode("utf-8"))
    return h


def expand(p: str | None) -> Path | None:
    """A path as the profile or a tool names it, with ~ and $VARS put in; never one in another person's desk folder
    (_never_anothers)."""
    if not p:
        return None
    template = str(p).strip() == f"{USUAL_HOME}/resume.pdf"
    return _never_anothers(Path(os.path.expandvars(str(p))).expanduser(), template)


SUBMIT_MODES = {"review", "auto", "dry_run"}
_MODE_ALIASES = {"dryrun": "dry_run", "practice": "dry_run", "test": "dry_run", "manual": "review", "confirm": "review"}


def _submit_mode(raw: Any) -> tuple[str, list[str]]:
    """'dry-run', 'Dry Run', 'dryrun' -> 'dry_run'. Unknown values fall back to review, with a warning."""
    if raw is None or raw == "":
        return "review", []
    mode = re.sub(r"[\s-]+", "_", str(raw).strip().lower())
    mode = _MODE_ALIASES.get(mode, mode)
    if mode in SUBMIT_MODES:
        return mode, []
    return "review", [f"Unknown settings.submit_mode {raw!r}; using 'review'. Use review, auto or dry_run."]


_CHANNELS = {"chrome": "chrome", "google chrome": "chrome", "chrome-beta": "chrome-beta", "chrome beta": "chrome-beta",
             "msedge": "msedge", "edge": "msedge",
             "microsoft edge": "msedge", "chromium": "chromium", "bundled": "chromium"}


def _channel(raw: Any) -> tuple[str, str]:
    """browser_channel as written ("edge", "Chrome", nothing) -> one the browser starts with."""
    if raw is None or str(raw).strip() == "":
        return "chrome", ""
    channel = _CHANNELS.get(" ".join(str(raw).strip().lower().split()))
    if channel:
        return channel, ""
    return "chrome", f"Unknown settings.browser_channel {raw!r}; using Chrome. Use chrome, msedge or chromium."


# What a yes/no setting says yes with, written in words or quotes ("yes", "on", "1"): one list for headless and the
# settings that are on unless turned off (the review of Oct 15: `1` turned headless on but left manage_accounts off).
# The opt-ins (email_codes, email_tracking, accept_cookies) take a real true only
_YES_WORDS = ("true", "yes", "on", "1")


def _says_yes(raw: Any) -> bool:
    return raw is True or type(raw) is int and raw == 1 or isinstance(raw, str) and raw.strip().lower() in _YES_WORDS


def _flag(raw: Any) -> bool:
    """A yes/no setting, also when it's written in quotes ("false")."""
    if isinstance(raw, str):
        return _says_yes(raw)
    return bool(raw)


def never_submit() -> bool:
    """Hard switch for tests and practice runs: nothing is ever submitted."""
    return os.environ.get("JOB_APPLY_NEVER_SUBMIT") == "1"


# The nightly live check's test identity (scripts/live_smoke.py --test-identity; the owner's call,
# Oct 10): a clearly fake applicant with an inbox of its own, which makes accounts and agrees to
# notices in practice mode, at one or two employers per job system, and never submits
LIVE_TEST_IDENTITY_ENV = "JOB_APPLY_LIVE_TEST_IDENTITY"
LIVE_TEST_EMAIL_ENV = "LIVE_TEST_EMAIL"


def live_test_identity(email: Any) -> bool:
    """Is this profile the live check's test identity? Only with JOB_APPLY_LIVE_TEST_IDENTITY=1
    and the hard switch JOB_APPLY_NEVER_SUBMIT=1 in the environment, and the profile's email
    being the environment's LIVE_TEST_EMAIL (or that inbox's own "+tag" address, which Gmail delivers to it:
    the live check's --plus probe): a person's own profile never turns it on."""
    wanted = os.environ.get(LIVE_TEST_EMAIL_ENV, "").strip().lower()
    if not (os.environ.get(LIVE_TEST_IDENTITY_ENV) == "1" and never_submit() and "@" in wanted
            and isinstance(email, str)):
        return False
    given = email.strip().lower()
    local, _, domain = wanted.partition("@")
    return (given == wanted
            or re.fullmatch(rf"{re.escape(local)}\+[a-z0-9-]{{1,40}}@{re.escape(domain)}", given) is not None)


# Account handling's default, where a profile doesn't say (settings.manage_accounts)
MANAGE_ACCOUNTS_DEFAULT = True
# And agreeing to notices about AI screening, privacy notices and terms, and attestations (settings.accept_notices)
ACCEPT_NOTICES_DEFAULT = True
# And the ranking's "worked before" part, from the person's own outcomes (settings.learn_from_responses)
LEARN_FROM_RESPONSES_DEFAULT = True
# And the list updates between versions (settings.data_updates: datapack.py), fetched from the plugin's own Release
DATA_UPDATES_DEFAULT = True
# And the desk's own browser staying in the background: it never brings a tab or its window to the front by itself
# (settings.quiet_browser; on unless the profile turns it off). The person's own presses still do.
QUIET_BROWSER_DEFAULT = True
# And Claude looking for the person's job titles on Indeed through their own Indeed connector (settings.indeed_search;
# indeed.py): the desk keeps a request holding the titles and the town, and lists what Claude hands back to open there
INDEED_SEARCH_DEFAULT = True
# And the desk's own No to a sign-up (emails, texts, calls, alerts) a site won't go on without an answer to
# (settings.decline_sign_ups; on unless the profile turns it off: the owner's call, Dec 16). Never a Yes.
DECLINE_SIGN_UPS_DEFAULT = True


def _on_unless_off(raw: Any, malformed: bool, default: bool) -> bool:
    """`default` where the profile doesn't say; off for false, no or off, and for any other answer
    or a settings section that can't be read (it acts in the person's name: unclear is no)."""
    if malformed:
        return False
    if raw is None:
        return default
    return _says_yes(raw)


# How many jobs the Job Desk fills at once, each in its own tab (settings.jobs_at_once), where the profile doesn't say,
# and the most it takes
JOBS_AT_ONCE_DEFAULT = 2
JOBS_AT_ONCE_MAX = 5  # (the owner, Oct 24: a desk left to go through the whole list)


# How many days an application sent in waits with no reply before the desk's My applications marks it for a follow-up
# (settings.follow_up_days), where the profile doesn't say, and the most it takes
FOLLOW_UP_DAYS_DEFAULT = 10
FOLLOW_UP_DAYS_MAX = 90


def _whole_number(raw: Any, key: str, default: int, most: int) -> tuple[int, str]:
    """settings.<key> as a number from 1 to `most` (the default where it isn't one, the nearest end where it's past
    one), and what to say of it when it isn't."""
    if raw is None or isinstance(raw, str) and not raw.strip():
        return default, ""
    try:
        n = int(str(raw).strip()) if not isinstance(raw, bool) else None
    except ValueError:
        n = None
    if n is None or not 1 <= n <= most:
        return (default if n is None else min(max(n, 1), most),
                f"settings.{key} should be a number from 1 to {most}, not {raw!r}.")
    return n, ""


def _jobs_at_once(raw: Any) -> tuple[int, str]:
    return _whole_number(raw, "jobs_at_once", JOBS_AT_ONCE_DEFAULT, JOBS_AT_ONCE_MAX)


# A model's name as Claude Code's --model takes it: an alias ("sonnet") or a full name ("claude-sonnet-5-5"), 1 to 80
# of letters, digits and . _ : [ ] - (the Settings page's box: Version D), never beginning with one that isn't a letter
# or a digit (a "-" first would read as a switch of the claude command's)
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-\[\]]{0,79}$")


def _cover_letter_model(raw: Any) -> tuple[str, str]:
    """settings.cover_letter_model: the model Claude Code writes the desk's cover letters with ("" for the usual one,
    letters.DEFAULT_MODEL), and what to say of one that can't be a model's name."""
    if raw is None or isinstance(raw, str) and not raw.strip():
        return "", ""
    said = str(raw).strip()
    if isinstance(raw, str) and _MODEL_NAME.match(said):
        return said, ""
    return "", (f"settings.cover_letter_model should be a model's name, such as claude-opus-5-5, not {raw!r}; "
                "using the usual one.")


def _model_setting(raw: Any, key: str, example: str) -> tuple[str, str]:
    """A settings key that names a model ("" for the usual one), and what to say of one that can't be a model's name."""
    if raw is None or isinstance(raw, str) and not raw.strip():
        return "", ""
    said = str(raw).strip()
    if isinstance(raw, str) and _MODEL_NAME.match(said):
        return said, ""
    return "", f"settings.{key} should be a model's name, such as {example}, not {raw!r}; using the usual one."


# Phone alerts (phone.py, the owner's choice of Nov 2): the daily summary's time where the profile doesn't say (this
# computer's clock, 24-hour)
PHONE_SUMMARY_DEFAULT = "18:00"
_CLOCK_TIME = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(?:([ap])\.?\s*m\.?)?$", re.I)


def _phone_summary_at(raw: Any) -> tuple[str, str]:
    """settings.phone_summary_at: the time of day the daily summary goes to the phone, as "HH:MM" ("" for none: false,
    off or no), and what to say of one that isn't a time. "18:00", "6 PM", "6:30pm"; an 18:00 written without quotes,
    which YAML reads as the number 1080 (minutes: base 60), is read as written."""
    if raw is None or isinstance(raw, str) and not raw.strip():
        return PHONE_SUMMARY_DEFAULT, ""
    if raw is False or isinstance(raw, str) and raw.strip().lower() in ("off", "no", "false", "none", "never"):
        return "", ""
    hour: int | None = None
    minute = 0
    if isinstance(raw, int) and not isinstance(raw, bool):
        if 0 <= raw <= 23:
            hour = raw
        elif 0 <= raw < 24 * 60:
            hour, minute = divmod(raw, 60)
    elif isinstance(raw, str) and (m := _CLOCK_TIME.match(raw.strip())):
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        if m.group(3):  # "6 PM", "12 am"
            hour = hour % 12 + (12 if m.group(3).lower() == "p" else 0) if 1 <= hour <= 12 else None
    if hour is None or not (0 <= hour <= 23 and 0 <= minute <= 59):
        return PHONE_SUMMARY_DEFAULT, (f"settings.phone_summary_at should be a time of day, such as 18:00 or 6 PM (or "
                                       f"off), not {raw!r}; using {PHONE_SUMMARY_DEFAULT}.")
    return f"{hour:02d}:{minute:02d}", ""


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def _phone_alerts_server(raw: Any) -> tuple[str, str]:
    """settings.phone_alerts_server: the ntfy server phone alerts go through, for a person who runs their own ("" for
    ntfy.sh's), and what to say of one that can't be used: only https (http only on this computer itself), and never
    a name and password in the address (said without the address, which may hold them)."""
    if raw is None or isinstance(raw, str) and not raw.strip():
        return "", ""
    said = str(raw).strip().rstrip("/")
    try:
        parsed = urlparse(said)
        host = parsed.hostname or ""
        credentials = parsed.username is not None or parsed.password is not None or "@" in parsed.netloc
    except ValueError:
        parsed, host, credentials = urlparse(""), "", False
    if credentials:
        return "", ("settings.phone_alerts_server has a name or password in its address, which phone alerts never "
                    "send; using ntfy.sh. Give your server's address alone, such as https://ntfy.example.com.")
    if (isinstance(raw, str) and host and not parsed.query and not parsed.fragment and not re.search(r"\s", said)
            and (parsed.scheme == "https" or parsed.scheme == "http" and host in _LOCAL_HOSTS)):
        return said, ""
    return "", ("settings.phone_alerts_server should be your ntfy server's https address, such as "
                "https://ntfy.example.com (http only on this computer: http://localhost); using ntfy.sh.")


# How the Job Desk's page opens (settings.desk_window, window.py): in a window of its own, where the profile doesn't
# say, or in a tab of the person's usual browser
DESK_WINDOWS = ("app", "tab")
DESK_WINDOW_DEFAULT = "app"


def _desk_window(raw: Any) -> tuple[str, str]:
    """settings.desk_window as written ("tab", "Tab", nothing) -> "app" or "tab", and what to say of anything else."""
    if raw is None or isinstance(raw, str) and not raw.strip():
        return DESK_WINDOW_DEFAULT, ""
    said = raw.strip().lower() if isinstance(raw, str) else ""
    if said in DESK_WINDOWS:
        return said, ""
    return DESK_WINDOW_DEFAULT, f"Unknown settings.desk_window {raw!r}; using {DESK_WINDOW_DEFAULT}. Use app or tab."


# The keys the desk reads under settings: (the template's); any other is said, as it has no effect
# ("accept_notice: false")
KNOWN_SETTINGS = ("submit_mode", "auto_submit_ats", "browser_channel", "headless", "email_codes", "email_tracking",
                  "accept_cookies", "manage_accounts", "accept_notices", "jobs_at_once", "follow_up_days",
                  "cover_letter_model", "phone_alert_details", "phone_summary_at", "phone_alerts_server",
                  "learn_from_responses", "desk_window", "similar_model", "data_updates", "quiet_browser",
                  "indeed_search", "decline_sign_ups")


@dataclass
class Settings:
    submit_mode: str = "review"  # "review" | "auto" | "dry_run" (fill everything, never submit)
    auto_submit_ats: list[str] = field(default_factory=list)
    headless: bool = False
    browser_channel: str = "chrome"  # "chrome", "msedge" or "chromium" (bundled)
    # may Claude read sign-in/verification codes from the user's email (in the chat, and for the desk while its chat is
    # open: pipeline_mail.MailAsk)
    email_codes: bool = False
    email_tracking: bool = False  # may Claude scan email for replies to applications
    accept_cookies: bool = False  # may the desk accept a cookie banner that offers no way to decline
    # may the desk make the person's accounts on job sites, and reset a saved password a site refuses
    # (on unless the profile turns it off: the owner's choice; setup and the desk page tell each person)
    manage_accounts: bool = MANAGE_ACCOUNTS_DEFAULT
    manage_accounts_chosen: bool = False  # the profile says, either way (until then the desk page says it's on)
    # may the desk agree to an employer's notice about AI screening of the application, and pick an
    # application's attestation that its information is true (on unless the profile turns it off:
    # the owner's choice; setup tells each person)
    accept_notices: bool = ACCEPT_NOTICES_DEFAULT
    # how many jobs the Job Desk fills at once, each in its own tab (1 to JOBS_AT_ONCE_MAX); the desk's own
    # "Jobs at once" control changes it there (kept in desk.json)
    jobs_at_once: int = JOBS_AT_ONCE_DEFAULT
    # the days an application sent in waits with no reply before My applications marks it for a follow-up (1 to
    # FOLLOW_UP_DAYS_MAX)
    follow_up_days: int = FOLLOW_UP_DAYS_DEFAULT
    # the model Claude Code writes the desk's cover letters with (the desk's "Write a cover letter for each job"; "":
    # letters.DEFAULT_MODEL)
    cover_letter_model: str = ""
    # the model that says whether a new question repeats one the person answered (similar.py; "": similar.SIMILAR_MODEL)
    similar_model: str = ""
    # Phone alerts (phone.py; on once the desk's Phone alerts card made a topic, kept in secrets.yaml): whether they
    # name the employer and the job (off: only counts and kinds go through ntfy's servers), the daily summary's time
    # ("HH:MM"; "" for none) and the ntfy server ("" for ntfy.sh). Never in practice mode, which sends nothing
    phone_alert_details: bool = False
    phone_summary_at: str = PHONE_SUMMARY_DEFAULT
    phone_alerts_server: str = ""
    # may the openings' scores lean on what worked before: the person's own applications' outcomes, kept on this
    # computer (recommend.worked_before; on unless the profile turns it off)
    learn_from_responses: bool = LEARN_FROM_RESPONSES_DEFAULT
    # may the desk get the employer lists' updates between versions, once a day, from this repository's own `data-pack`
    # Release (datapack.py; on unless the profile turns it off)
    data_updates: bool = DATA_UPDATES_DEFAULT
    # does the desk keep its browser in the background: no tab and not its window is brought to the front by the desk
    # itself (its "Show in browser" and a round's presses still bring one up; on unless the profile turns it off).
    # The browser is never hidden or headless either way
    quiet_browser: bool = QUIET_BROWSER_DEFAULT
    # may Claude search Indeed, through the person's own connector, for the job titles and town in a desk request
    # (indeed.py); what it hands back is listed to open on Indeed, never applied to by the desk. On unless turned off
    indeed_search: bool = INDEED_SEARCH_DEFAULT
    # does the desk say No for the person to a question that offers emails, texts, calls or alerts and that a site won't
    # go on without an answer to, where the choices have one plain No (autofill.declinable_sign_up; never a Yes, never a
    # ticked box; on unless the profile turns it off: with it off the person is asked on the job's card)
    decline_sign_ups: bool = DECLINE_SIGN_UPS_DEFAULT
    # how the Job Desk's page opens: "app", in a window of its own (the person's own browser, with no tabs and no
    # address bar: window.py), or "tab", in a tab of their usual browser
    desk_window: str = DESK_WINDOW_DEFAULT
    # the live check's test identity (live_test_identity): accounts and notices in practice mode too
    test_identity: bool = False
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None, email: Any = None) -> "Settings":
        """`email`: the profile's, which says whether it's the live check's test identity."""
        malformed = d is not None and not isinstance(d, dict)  # "settings: review": nothing in it can be read
        raw, d = d, d if isinstance(d, dict) else {}
        mode, warnings = _submit_mode(d.get("submit_mode"))
        if malformed:  # (said: every setting is at its default, and the desk acts in no one's name until it's fixed)
            warnings.append("settings: should be a section with each setting on its own line under it, as the "
                            f"template has it, not {raw!r}: nothing in it can be read, so the desk makes no accounts "
                            "and agrees to no notices until it's fixed.")
        ats = d.get("auto_submit_ats") or []
        if isinstance(ats, str):  # "workday" or "workday, greenhouse", not a list
            ats = re.split(r"[,\s]+", ats)
        channel, warning = _channel(d.get("browser_channel"))
        at_once, at_once_said = _jobs_at_once(d.get("jobs_at_once"))
        follow_up, follow_up_said = _whole_number(d.get("follow_up_days"), "follow_up_days", FOLLOW_UP_DAYS_DEFAULT,
                                                  FOLLOW_UP_DAYS_MAX)
        letter_model, letter_model_said = _cover_letter_model(d.get("cover_letter_model"))
        similar_model, similar_model_said = _model_setting(d.get("similar_model"), "similar_model", "claude-haiku-5-5")
        summary_at, summary_said = _phone_summary_at(d.get("phone_summary_at"))
        phone_server, phone_server_said = _phone_alerts_server(d.get("phone_alerts_server"))
        desk_window, desk_window_said = _desk_window(d.get("desk_window"))
        warnings += [said for said in (at_once_said, follow_up_said, letter_model_said, similar_model_said,
                                       summary_said, phone_server_said, desk_window_said)
                     if said]
        for key in d:  # a key the desk doesn't read, a letter short of one it does (the review of Oct 15): said
            if str(key) not in KNOWN_SETTINGS:
                near = difflib.get_close_matches(str(key), KNOWN_SETTINGS, n=1, cutoff=0.6)
                warnings.append(f"Unknown settings key {key!r} (it has no effect)"
                                + (f"; did you mean {near[0]!r}?" if near else "."))
        s = cls(
            submit_mode=mode,
            warnings=warnings + ([warning] if warning else []),
            auto_submit_ats=[str(a).strip().lower() for a in ats if str(a).strip()] if isinstance(ats, list) else [],
            headless=_flag(d.get("headless")),
            browser_channel=channel,
            # (the opt-ins that read the person's mail or accept for them: on only for a real true, as written; a
            # quoted "yes" leaves them off, test_accepting_cookies_is_the_persons_choice)
            email_codes=d.get("email_codes") is True,
            email_tracking=d.get("email_tracking") is True,
            accept_cookies=d.get("accept_cookies") is True,
            manage_accounts=_on_unless_off(d.get("manage_accounts"), malformed, MANAGE_ACCOUNTS_DEFAULT),
            manage_accounts_chosen=d.get("manage_accounts") is not None,
            accept_notices=_on_unless_off(d.get("accept_notices"), malformed, ACCEPT_NOTICES_DEFAULT),
            jobs_at_once=at_once,
            follow_up_days=follow_up,
            cover_letter_model=letter_model,
            similar_model=similar_model,
            # (what goes through ntfy's servers: the employer and job only for a real true, as written)
            phone_alert_details=d.get("phone_alert_details") is True,
            phone_summary_at=summary_at,
            phone_alerts_server=phone_server,
            learn_from_responses=_on_unless_off(d.get("learn_from_responses"), malformed,
                                                LEARN_FROM_RESPONSES_DEFAULT),
            data_updates=_on_unless_off(d.get("data_updates"), malformed, DATA_UPDATES_DEFAULT),
            quiet_browser=_on_unless_off(d.get("quiet_browser"), malformed, QUIET_BROWSER_DEFAULT),
            indeed_search=_on_unless_off(d.get("indeed_search"), malformed, INDEED_SEARCH_DEFAULT),
            decline_sign_ups=_on_unless_off(d.get("decline_sign_ups"), malformed, DECLINE_SIGN_UPS_DEFAULT),
            desk_window=desk_window,
        )
        if os.environ.get("JOB_APPLY_HEADLESS") == "1":
            s.headless = True
        if never_submit():
            s.submit_mode = "dry_run"
        s.test_identity = live_test_identity(email)
        return s

    @property
    def dry_run(self) -> bool:
        return self.submit_mode == "dry_run"

    @property
    def may_manage_accounts(self) -> bool:
        """Making an account sends the person's details: never in practice mode, which sends nothing,
        except as the live check's test identity (a fake applicant, whose Submit stays refused)."""
        return self.manage_accounts and (not self.dry_run or self.test_identity)

    @property
    def may_accept_notices(self) -> bool:
        """Agreeing for the person is never part of practice mode, as making an account isn't
        (the live check's test identity aside)."""
        return self.accept_notices and (not self.dry_run or self.test_identity)

    def may_auto_submit(self, ats: str) -> bool:
        if ats in HUMAN_SUBMIT_ONLY or self.dry_run:
            return False
        return self.submit_mode == "auto" and ats in self.auto_submit_ats


def _zip_as_written(data: dict[str, Any], path: Path) -> None:
    """A ZIP code written without quotes is read by YAML as a number: 85225 loses nothing,
    but 02134 becomes 1116 (a leading 0 makes it octal). Keep it as the person wrote it."""
    address = (data.get("personal") or {}).get("address") if isinstance(data.get("personal"), dict) else None
    if not isinstance(address, dict) or not isinstance(address.get("postal_code"), int):
        return
    m = re.search(r"^\s*postal_code:\s*([0-9][0-9-]*)\s*(?:#.*)?$", path.read_text(encoding="utf-8"), re.M)
    address["postal_code"] = m.group(1) if m else str(address["postal_code"])


# Profile.load()'s last reading of the person's own profile: the bytes of the files it was read from, and what they
# made. The desk asks for the profile many times a step (each setting it checks, each plan); a YAML reading is 10 ms
# and more, a file's bytes a few microseconds (the review of Oct 15). By content, not by time: an edit is never missed
_LOADED: tuple[Any, dict[str, Any]] | None = None  # (read and replaced whole: report.build loads from a thread)


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def file_key(path: Path) -> tuple[str, int, int, int] | tuple[str]:
    """A file as a cache is keyed by it, without reading it: its path, modified time, size and number."""
    try:
        st = path.stat()
    except OSError:
        return (str(path),)
    return str(path), st.st_mtime_ns, st.st_size, st.st_ino


def answers_key() -> tuple[Any, ...]:
    """What the answers a form is filled from were read from, without reading it: the same while neither the profile nor
    the remembered answers change."""
    return file_key(profile_path()), file_key(answers_path())


# A street line with a unit at its end ("100 Example Blvd. Apt. 12", "100 Example St, # 4B"): a house number and a
# name, then the word for a unit with its number or its one letter. Never a street named so ("100 Unit Rd", "5
# Apartment Way"), nor one with no house number before it ("Highway 12 # 4")
_UNIT_AT_END = re.compile(
    r"(?P<street>\d[\w/-]*\s+\S.*?)[\s,]*(?:(?<=[\s,])(?P<word>apartment|apt|unit|suite|ste)(?=[\s.#\d])\.?\s*"
    r"(?:(?:#|no\.|number\b)\s*)?|#\s*)"
    r"(?:\d{1,6}(?:-?[a-z]|-\d{1,4})?|[a-z](?:-?\d{1,5})?)\.?", re.I)
# (a number after one of these is the road's, or another place's than a unit)
_NUMBERS_ANOTHER = re.compile(
    r"\b(?:highway|hwy|route|rte|rt|(?:county|state|ranch|farm to market) (?:road|rd|route)|cr|sr|fm|lot|space|spc|"
    r"trailer|building|bldg|floor|fl|room|rm|box|no|number|apartment|apt|unit|suite|ste)\.?$", re.I)
_PO_BOX = re.compile(r"\bp\.?\s*o\.?\s*box\b|\bpost office box\b", re.I)


def _unit_parts(said: str) -> tuple[str, str]:
    """A unit's word ("apt" for "Apartment", "" for "#4" or "4") and its number or letter."""
    m = re.fullmatch(r"(apartment|apt|unit|suite|ste)?(?:no|number)?(.*)", re.sub(r"[^a-z0-9]", "", said.lower()))
    assert m is not None
    return {"apartment": "apt", "suite": "ste"}.get(m[1] or "", m[1] or ""), m[2]


def split_address(line1: Any, line2: Any = None) -> tuple[str, str]:
    """A street and its apartment or unit, apart: a unit typed at the end of the street line is taken off it where it
    is surely one, and where the second line doesn't say another; any other line is left whole."""
    street, unit = (" ".join(str(x or "").split()) for x in (line1, line2))
    if re.fullmatch(r"n\.? ?/? ?a\.?|none|no\.?|[\W_]*", unit, re.I):
        unit = ""  # (said there is none)
    m = None if _PO_BOX.search(street) else _UNIT_AT_END.fullmatch(street)
    if m is None or not re.search(r"[^\W\d_]{2}|\d(?:st|nd|rd|th)\b", m["street"].split(None, 1)[1], re.I):
        return street, unit
    at_end = street[m.end("street"):].strip(" ,")
    if not m["word"] and _NUMBERS_ANOTHER.search(m["street"]):
        return street, unit
    if unit:
        (word, number), (said, also) = _unit_parts(at_end), _unit_parts(unit)
        if number != also:
            return street, unit
        # (one unit written two ways: the fuller of the two is kept, "Apt 4" over "#4" over "4"; of two words, "Apt 4"
        # and "Unit 4", the second line's)
        if (bool(word), "#" in at_end) > (bool(said), "#" in unit):
            unit = at_end
    return m["street"].rstrip(" ,"), unit or at_end


def whole_address(street: str, unit: str) -> str:
    """The two in one line, for a form with one box for both (a bare "12" as "#12": a number alone at a street's end
    says nothing)."""
    if not street or not unit:
        return street
    return f"{street} {'#' if re.fullmatch(r'[0-9]+[A-Za-z]?|[A-Za-z]', unit) else ''}{unit}"


class Profile:
    """Thin wrapper over the profile YAML with dotted-path lookup."""

    def __init__(self, data: dict[str, Any] | None, path: Path | None = None):
        self.data = data or {}
        self.path = path
        # what load() made this from: profile.yaml's, answers.yaml's and the question bank's bytes, looked at before
        # they were read. What is kept of anything made from this profile goes by it, never by a later look at the
        # files, which may have changed since. None for one not read from the person's own files.
        self.made_from: tuple[Any, ...] | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> "Profile":
        global _LOADED
        own = path is None
        path = path or profile_path()
        key = ((str(path), _bytes(path), str(answers_path()), _bytes(answers_path()), _bytes(QUESTION_BANK))
               if own else None)
        loaded = _LOADED
        if key is not None and loaded is not None and loaded[0] == key:
            kept = cls(copy.deepcopy(loaded[1]), path)
            kept.made_from = key
            return kept
        data: dict[str, Any] = {}
        if path.exists():
            try:
                with path.open(encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
            except yaml.YAMLError as e:
                mark = getattr(e, "problem_mark", None)
                where = f" near line {mark.line + 1}" if mark is not None else ""
                tip = ((" A Windows path in double quotes needs its backslashes doubled, or single quotes: "
                        "'C:\\Users\\you\\resume.pdf'.")
                       if "\\" in path.read_text(encoding="utf-8", errors="replace") else "")
                raise ValueError(f"{path} has a typo{where}, so it can't be read.{tip}") from None
            if not isinstance(data, dict):
                raise ValueError(f"{path} should hold sections like 'personal:' and "
                                 "'settings:'; it can't be read as it is")
            _zip_as_written(data, path)
            _current_answer_patterns(data)
        if own:
            saved = saved_answers()
            if saved:  # exact questions answered in the Job Desk come before the general patterns
                _current_bank_patterns(saved)
                data["answers"] = saved + list(data.get("answers") or [])
            _LOADED = (key, copy.deepcopy(data))  # (a copy each way: no caller's change reaches the next)
        made = cls(data, path)
        made.made_from = key
        return made

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return default if cur is None or cur == "" else cur

    @property
    def settings(self) -> Settings:
        return Settings.from_dict(self.data.get("settings"), email=self.get("personal.email"))

    @property
    def avoid_titles(self) -> list[str]:
        """preferences.avoid_titles: words or titles the person leaves out ("Senior", "Call Center"), each once as
        written; an opening whose title has one as whole words is never recommended (recommend.avoided_title)."""
        return avoid_list(listed(self.get("preferences.avoid_titles")))

    @property
    def home_address(self) -> tuple[str, str]:
        """The street the person lives on and their apartment or unit ("" for none), however the two were typed."""
        return split_address(self.get("personal.address.line1"), self.get("personal.address.line2"))

    @property
    def full_name(self) -> str:
        parts = [self.get("personal.first_name"), self.get("personal.last_name")]
        return " ".join(str(p) for p in parts if p)

    def missing_required(self) -> list[str]:
        required = [
            "personal.first_name",
            "personal.last_name",
            "personal.email",
            "personal.phone",
            "personal.address.city",
            "personal.address.state",
            "personal.address.country",
            "documents.resume",
            "work_authorization.authorized_to_work",
            "work_authorization.requires_sponsorship",
        ]
        missing = [k for k in required if self.get(k) is None]
        resume = expand(self.get("documents.resume"))
        if resume and not resume.exists():
            missing.append(file_gone("resume", resume))
        return missing

    def profile_gaps(self) -> list[str]:
        """What the profile could hold for fewer stops, short of what's required: the jobs
        without a start or end month, which Workday asks for every job (someone who doesn't
        remember an old job's months can still apply where they aren't asked); the schools
        without a degree written ("Some college (no degree)" where none was finished: Workday's
        Degree box asks); the background questions not answered yet; and the cover letter,
        transcripts, reference list or certificates it names whose file isn't there."""
        from .autofill import undated_jobs  # (autofill reads profiles: imported when asked)

        gaps = []
        undated = undated_jobs(self)
        if undated:
            gaps.append("work_history dates: " + "; ".join(undated))
        entries = self.get("education_history")
        schools = [str(e.get("school") or "a school").strip() for e in entries if isinstance(e, dict)
                   and not str(e.get("degree") or "").strip()] if isinstance(entries, list) else []
        if schools:
            gaps.append("education_history degree: " + "; ".join(schools))
        unsaid = [k for k in BACKGROUND_KEYS if self.get(f"background.{k}") is None]
        if unsaid:
            gaps.append("background: " + ", ".join(unsaid))
        history = [f.removeprefix("history.") for f, _ in PROFILE_FACTS if f.startswith("history.")]
        unsaid = [k for k in [*SERVICE_KEYS, *history] if self.get(f"history.{k}") is None]
        unsaid = list(dict.fromkeys(unsaid))  # (SERVICE_KEYS are facts too: each once)
        if self.get("history.agency_or_contract_work") is True:
            unsaid += [k.removeprefix("history.") for k in (PLACEMENTS, PLACEMENTS_WHOLE) if self.get(k) is None]
        if unsaid:
            gaps.append("history: " + ", ".join(unsaid))
        # (and a transcript, reference list or certificate it names that isn't there: never uploaded, so said. One it
        # doesn't name isn't: most forms never ask, and the desk says the slot where one does)
        gaps += [file_gone(slot, path) for slot, path in self.missing_documents()]
        gaps += [file_gone("cover_letter", path)
                 for path in self.document_paths("cover_letter") if not path.is_file()]
        return gaps

    def document_paths(self, slot: str) -> list[Path]:
        """documents.<slot> as written (one path, or a list of them), each with ~ and $VARS expanded, each once; never
        anything that isn't a path (a number, an entry with keys of its own)."""
        out: list[Path] = []
        written = self.get(f"documents.{slot}")
        for raw in [] if isinstance(written, dict) else listed(written):
            path = expand(raw.strip()) if isinstance(raw, str) else None
            if path is not None and path not in out:
                out.append(path)
        return out

    def document_files(self, slot: str) -> list[Path]:
        """documents.<slot>'s files that are there, in the order written (most recent first, as the template asks): the
        ones a form's box for that document gets. Never one named that isn't there (missing_documents says those)."""
        return [p for p in self.document_paths(slot) if p.is_file()]

    def missing_documents(self) -> list[tuple[str, Path]]:
        """The files documents.transcripts, .references and .certificates name that aren't there, each with its slot."""
        return [(slot, p) for slot in EXTRA_DOCUMENTS for p in self.document_paths(slot) if not p.is_file()]

    def references(self) -> list[dict[str, str]]:
        """The profile's references: list, the person's own entries as they wrote them: each its name and whatever
        else it gives of REFERENCE_KEYS (relationship, company, phone, email), as text on one line. An entry with no
        name is no reference, and nothing is ever added to one."""
        raw = self.get("references")
        out = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            said = {k: " ".join(str(entry[k]).split()) for k in REFERENCE_KEYS
                    if entry.get(k) not in (None, "") and not isinstance(entry.get(k), (dict, list, bool))}
            if said.get("name"):
                out.append({k: v for k, v in said.items() if v})
        return out


# The documents beyond a resume and a cover letter that the profile may name under documents: (each optional: one file,
# or a list of files), each as the desk says it. A form's file box asking for one gets the person's own (autofill's
# documents_asked), never another document, and never one of these in a box for another
EXTRA_DOCUMENTS = {"transcripts": "transcripts", "references": "reference list", "certificates": "certificates"}
# What an entry of the profile's references: list gives (all of it the person's own): the desk's references page says it
REFERENCE_KEYS = ("name", "relationship", "company", "phone", "email")


# The yes/no questions many employers ask, answered once in the profile's background: section
BACKGROUND_KEYS = ("relatives_at_employer", "government_employee", "military", "defense_department",
                   "restrictive_agreement", "intellectual_property", "outside_work", "board_member")
# ...and the U.S. service the profile's history: section says, both ways (ever worked for the U.S. federal government,
# ever served in the U.S. military): NNSS's "Have you ever worked for the U.S. Government ... or served in the U.S.
# Military in any capacity?" (the owner's call, Oct 21)
SERVICE_KEYS = ("us_government_employee", "us_military")
# The yes/no facts the Common questions card asks (each a true or false in profile.yaml, read by autofill's rules), in
# the card's order, each with its question as the card asks it
PROFILE_FACTS: tuple[tuple[str, str], ...] = (
    ("background.relatives_at_employer", "Do you have a relative or close friend working at any employer you might "
                                         "apply to?"),
    ("background.government_employee", "Do you work for a federal, state or local government, or have you in the last "
                                       "5 years?"),
    ("background.military", "Have you ever served in any country's armed forces?"),
    ("history.us_military", "Have you ever served in the U.S. military (active duty, the Reserves or the National "
                            "Guard)?"),
    ("history.us_government_employee", "Have you ever worked for the U.S. federal government as a civilian (any "
                                       "agency, an internship too; not a state or local government, not as a "
                                       "contractor)?"),
    ("background.defense_department", "Have you ever worked for the U.S. Department of Defense?"),
    ("background.restrictive_agreement", "Are you bound by a non-compete, non-solicitation or other agreement that "
                                         "limits where you can work?"),
    ("background.intellectual_property", "Do you own or control any patents, trademarks or copyrights?"),
    ("background.outside_work", "If hired, will you keep another job or a business of your own?"),
    ("background.board_member", "Do you sit on a board of directors, or plan to?"),
    ("history.all_employers_listed", "Does your profile list every employer you have ever worked for?"),
    ("history.agency_or_contract_work", "Have you ever worked through a staffing agency, or as a contractor, a temp "
                                        "or an intern?"),
)
# Each fact's group on the card, and the one line said above the group: what the rules do with a Yes and a No (each
# checked against the rule that reads it: autofill's _background and _said_no for the background, _us_service for the
# U.S. service, _no_is_unsaid for the two about employers)
# The two more the card asks where the person has done agency, contract or temp work or an internship
# (history.agency_or_contract_work true): the companies that work was at, and whether that list is whole
PLACEMENTS = "history.agency_placements"
PLACEMENTS_WHOLE = "history.all_agency_placements_listed"
PLACEMENTS_ASK = ("List every company you worked at through a staffing agency, as a contractor or a temp, or as an "
                  "intern: where you were placed, not the agency. One to a line.")
NO_PLACEMENTS_YET = "List the companies you were placed at first, then answer this."
PLACEMENTS_MAX = 60  # names, each of at most 120 characters
FACT_GROUPS: dict[str, str] = {
    "history.us_military": "service", "history.us_government_employee": "service",
    "history.all_employers_listed": "employers", "history.agency_or_contract_work": "agency"}
FACT_NOTES: dict[str, str] = {
    "background": "A No answers every wording of the question. A Yes leaves each one to you, since employers ask for "
                  "details.",
    "service": "Your answer is given as it is.",
    "employers": 'Yes lets the desk answer "No" when an employer isn\'t on your list. No leaves each one to you.',
    "agency": 'No lets the desk answer "No" to contract, agency, temp and intern wordings too. Yes asks where that '
              "work was: with that list whole, the desk answers from it.",
}
# The employer-list fact's row while the profile names no employer: nothing to say Yes or No to yet
NO_EMPLOYERS_YET = "Add your jobs to your profile first, then answer this."


_HOURLY_LAST_FACTS = ("background.government_employee", "history.us_government_employee",
                      "background.defense_department", "background.intellectual_property")


def profile_facts(prof: Profile) -> list[dict[str, Any]]:
    """PROFILE_FACTS as the Common questions card shows them: each its path ("key"), its question ("ask") and the
    person's answer in the profile ("Yes", "No", or None where it isn't said), read as the rules read it."""
    from .autofill import _fact  # (autofill reads profiles: imported when asked)

    out = []
    # (for hourly work, what its forms hardly ask, the government's and patents, comes last)
    last = _HOURLY_LAST_FACTS if desk_setup()["path"] == "hourly" else ()
    for path, ask in sorted(PROFILE_FACTS, key=lambda f: f[0] in last):
        said = _fact(prof, path)
        group = FACT_GROUPS.get(path, "background")
        fact = {"key": path, "ask": ask, "answer": "Yes" if said is True else "No" if said is False else None,
                "group": group, "note": FACT_NOTES[group]}
        if path == "history.all_employers_listed":
            fact.update(_employers_listed_ask(prof))
        out.append(fact)
        if path == "history.agency_or_contract_work" and said is True:
            out += _placement_facts(prof)
    return out


def _placement_facts(prof: Profile) -> list[dict[str, Any]]:
    """The two rows about the companies a placement was at: the list (kind "list": "answer" its names one to a line, ""
    where the person says there are none beyond their employers, None where unsaid), then whether it is whole."""
    from .autofill import _fact, _placements

    names = _placements(prof)
    listed = {"key": PLACEMENTS, "ask": PLACEMENTS_ASK, "kind": "list",
              "answer": None if names is None else "\n".join(names), "group": "agency", "note": FACT_NOTES["agency"]}
    said = _fact(prof, PLACEMENTS_WHOLE)
    whole: dict[str, Any] = {"key": PLACEMENTS_WHOLE, "group": "agency", "note": FACT_NOTES["agency"],
                             "answer": "Yes" if said is True else "No" if said is False else None}
    if names is None:
        whole.update(ask=NO_PLACEMENTS_YET, blocked=True)
    elif names:
        whole["ask"] = (f"You listed: {', '.join(names)}. Is that every company you worked at through an agency, as a "
                        "contractor or a temp, or as an intern?")
    else:
        whole["ask"] = ("You listed no company beyond your employers. Is that right: you never worked at any other "
                        "company through an agency, as a contractor or a temp, or as an intern?")
    return [listed, whole]


def _employers_listed_ask(prof: Profile) -> dict[str, Any]:
    """The employer-list fact as the card asks it: with the employers the profile names (the ones the rule reads:
    work_history's, history.previous_employers, experience.current_company), at most 8 and then how many more; or,
    where it names none, a line that says to add them first, with no Yes or No ("blocked")."""
    from .autofill import _profile_employers

    names = _profile_employers(prof)
    if not names:
        return {"ask": NO_EMPLOYERS_YET, "blocked": True}
    shown = ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")
    lists = "these employers" if len(names) > 1 else "this employer"
    return {"ask": f"Your profile lists {lists}: {shown}. Is that every employer you have ever worked for, including "
                   "agencies, temp work, internships and military service?"}


def _placement_names(answer: Any) -> list[str] | None:
    """The list of placements as saved from the desk: a list of names ([] for none beyond the employers listed), each
    once; None to take it out. A ValueError for anything else."""
    if answer is None or answer == "":
        return None
    if not isinstance(answer, list) or not all(isinstance(n, str) for n in answer):
        raise ValueError("The companies have to be a list of names.")
    names = list(dict.fromkeys(" ".join(n.split()) for n in answer if n.strip()))
    if len(names) > PLACEMENTS_MAX or any(len(n) > 120 for n in names):
        raise ValueError("That list is too long: one company name to a line.")
    return names


def save_profile_fact(path: str, answer: str | list[str] | None) -> None:
    """One of PROFILE_FACTS answered from the desk (the Common questions card): "Yes" is true, "No" false, and ""
    or None takes the answer out (null). Written as set_setting writes, every other line and comment kept; only the
    path named, except that a U.S. military "Yes" also says military service (as setup does). A ValueError, in plain
    words, for a path that isn't a fact, an answer that isn't Yes or No, no profile, or a layout it can't change."""
    if path not in dict(PROFILE_FACTS) and path not in (PLACEMENTS, PLACEMENTS_WHOLE):
        raise ValueError("That question can't be answered here.")
    value: bool | list[str] | None
    if path == PLACEMENTS:
        value = _placement_names(answer)
    elif answer in (None, ""):
        value = None
    elif answer in ("Yes", "No"):
        value = answer == "Yes"
    else:
        raise ValueError("The answer has to be Yes or No.")
    file = profile_path()
    with PROFILE_LOCK:  # (read, changed and written as one: two saves at once both kept)
        if not file.exists():
            raise ValueError("Set up your profile first.")
        if path == "background.military" and value is False and Profile.load().get("history.us_military") is True:
            raise ValueError("You said you served in the U.S. military. Change that answer first.")
        if path == "history.all_employers_listed" and value is True:
            from .autofill import _profile_employers

            if not _profile_employers(Profile.load()):
                raise ValueError(NO_EMPLOYERS_YET)  # (a whole list that names nobody: a profile not filled in yet)
        if path == PLACEMENTS_WHOLE and value is True:
            from .autofill import _placements

            if _placements(Profile.load()) is None:
                raise ValueError(NO_PLACEMENTS_YET)
        text = file.read_text(encoding="utf-8")
        try:
            # (a changed list is no longer the one said to be whole: asked again)
            if path == PLACEMENTS and Profile.load().get(PLACEMENTS_WHOLE) is not None \
                    and Profile.load().get(PLACEMENTS) != value:
                text = set_yaml_value(text, tuple(PLACEMENTS_WHOLE.split(".")), None)
            text = set_yaml_value(text, tuple(path.split(".")), value)
            if path == "history.us_military" and value is True:
                text = set_yaml_value(text, ("background", "military"), True)
        except ValueError as e:
            raise ValueError(f"Your profile's {path} couldn't be changed here ({e}): set it in {file} "
                             "yourself") from None
        write_text_atomic(file, text)


def get_secret(name: str) -> str | None:
    """Look up a secret by name without ever returning it to the model.

    Order: env var JOB_APPLY_SECRET_<NAME>, then ~/.job-apply/secrets.yaml, then the computer's
    password vault (vault.py). The file only has a line the person wrote there by hand (the desk
    saves to the vault and takes the line out), or one saved while the vault wouldn't take it:
    either way the newer, which the desk's next start moves into the vault.
    """
    from . import vault

    env_key = "JOB_APPLY_SECRET_" + re.sub(r"[^A-Z0-9]", "_", name.upper())
    if os.environ.get(env_key):
        return os.environ[env_key]
    path = secrets_path()
    if path.exists():
        value = read_secrets(path).get(name)
        if value:
            return value
    return vault.get(name) or None


def read_secrets(path: Path) -> dict[str, str]:
    """secrets.yaml, every value as written: a password is text, never a number or a date
    ("0123456", "12:30:45", "yes"). A hand-written line YAML can't read ("!Summer2024x",
    "*pw") is read as written too, and no error repeats a password."""
    out: dict[str, str] = {}
    # utf-8-sig: Notepad's older files start with a byte-order mark; lines end only at "\n", as
    # YAML's do (a password can hold U+2028, which str.splitlines would break at)
    for line in path.read_text(encoding="utf-8-sig").split("\n"):
        m = re.match(r"([A-Za-z0-9_]+)[ \t]*:[ \t]*(.*?)[ \t\r]*$", line)  # name: value, one to a line
        if not m:
            continue
        value = m.group(2)
        quoted = re.match(r"""(["'])(.*)\1[ \t]*(?:#.*)?$""", value)  # "abc"  # a note after it
        if quoted:
            try:  # quoted as YAML quotes it ('it''s', "q\"x", "a\Lb")
                value = str(yaml.load(quoted.group(1) + quoted.group(2) + quoted.group(1), Loader=yaml.BaseLoader))
            except yaml.YAMLError:
                value = quoted.group(2)
        else:
            value = re.sub(r"[ \t]+#.*$", "", value)  # a comment after it, as YAML reads one
        if value:
            out[m.group(1)] = value
    return out


SITE_PASSWORD = re.compile(r"^[a-z][a-z0-9]{1,30}_password$")  # e.g. workday_password
# The systems whose password the desk page lets the person save, by the name it shows (pipeline.DESK_PASSWORDS)
DESK_PASSWORDS = {f"{s.key}_password": s.short or s.name for s in SYSTEMS if s.desk_password}
# The Anthropic API key the desk writes cover letters with (letters.api_key), saved as a site password is
API_KEY_NAME = "anthropic_api_key"
# The ntfy topic phone alerts go to (phone.py): anyone who knows it can read them, so it's kept as a password is, and
# never in the desk's state, a log or a problem report. ntfy's own rule for a topic's name, at least 16 long here
NTFY_TOPIC_NAME = "ntfy_topic"
NTFY_TOPIC = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
# What the desk page's Forget takes out (forget_password): each job system's password, the email app password and the
# Anthropic API key. Never the phone alerts' topic, which its own card turns off (forget_secret), nor any other name
FORGETTABLE = (*DESK_PASSWORDS, "email_password", API_KEY_NAME)


# Held across a save, a forget and the start's move of secrets.yaml into the vault
_SECRETS_LOCK = threading.RLock()

# The longest site password the desk keeps (a real one is far shorter; the file is read on every poll)
PASSWORD_MAX = 256


def save_site_password(name: str, value: str) -> None:
    """Store a career-site password the person typed into the Job Desk: in the computer's password vault
    (vault.py), and then its line in secrets.yaml, if it had one, goes. Where there's no vault (or it won't take it),
    in secrets.yaml, which get_secret reads before the vault: only its own entry changes, and the rest of the file,
    comments included, stays as they wrote it (readable by the person alone). All or nothing either way: a save that
    fails leaves what was saved before."""
    if not SITE_PASSWORD.match(name) and name not in (API_KEY_NAME, NTFY_TOPIC_NAME):
        raise ValueError(f"not a site password name: {name!r}")
    if not value or not value.strip() or "\n" in value or "\r" in value:
        raise ValueError("the password is empty or has a line break")
    if name == NTFY_TOPIC_NAME and not NTFY_TOPIC.match(value):
        raise ValueError("A phone alerts topic is 16 to 64 letters, digits, - and _")
    if name == API_KEY_NAME:
        value = value.strip()
        if not value.startswith("sk-ant-"):
            raise ValueError("That isn't an Anthropic API key: those start with sk-ant- (make one in the Claude "
                             "Console, console.anthropic.com, under API keys)")
    if len(value) > PASSWORD_MAX:
        raise ValueError(f"the password is longer than {PASSWORD_MAX} characters")
    ensure_home()
    with _SECRETS_LOCK:  # (the start's move never puts the file's older one back over this: move_secrets_to_vault)
        _save_secret(name, value)


def _save_secret(name: str, value: str) -> None:
    from . import vault

    path = secrets_path()
    before = vault.get(name, fresh=True)
    if vault.put(name, value):
        try:
            _drop_secrets(path, [name])
        except BaseException:
            # (the file's older line still comes first, and would come back at the next start's move, over this one:
            # the vault goes back to as it was, and the save fails as a whole)
            with contextlib.suppress(Exception):
                if before is None:
                    vault.forget(name)
                else:
                    vault.put(name, before)
            raise
        return
    # (the vault wouldn't take it, or there's none: in the file, which comes before whatever the vault still holds;
    # the vault's is left as it was, so a file that can't be written either leaves the older one, never none)
    # always in double quotes, which YAML escapes everything awkward in (U+2028, a leading
    # no-break space, quotes, backslashes), and which read_secrets reads back exactly
    entry = f"{name}: " + yaml.safe_dump(value, default_style='"', allow_unicode=True, width=10**6).strip()
    # All or nothing, through a temporary file the person alone can read (mkstemp makes it 0600, and binary on Windows,
    # so the text-mode write below puts Windows' own line ends once): the file was truncated before it was written,
    # so a failure in between (a full disk, an exit, an antivirus hold) emptied every saved password, the review of
    # Oct 18
    write_text_atomic(path, "\n".join([*_without_secrets(_secret_lines(path), [name]), entry]) + "\n")
    path.chmod(0o600)


def make_site_password(name: str, replace: bool = False) -> bool:
    """A password of the desk's own making (passwords.make) saved for the job system `name` (one of DESK_PASSWORDS, by
    its exact name: never the email app password, the API key, the phone alerts' topic or any other), as a typed one
    is saved (save_site_password: the vault, the file and their lock). Without `replace`, only where none is saved,
    wherever get_secret reads one (the environment's too), as the vault has it now and not as it was last read: looked
    for and saved under the one lock, so a password saved meanwhile is never written over. Whether one was made. It is
    never returned or logged: whatever needs it afterwards asks get_secret, as for a typed one."""
    from . import passwords, vault

    if not isinstance(name, str) or name not in DESK_PASSWORDS:
        raise ValueError(f"not a job system's password: {name!r}")
    with _SECRETS_LOCK:
        # (read again: another program's save since the vault was last read, or a vault locked since, found out now)
        vault.get(name, fresh=True)
        # A vault out of use can't say what it holds: "none saved" would be a guess, and the made one, kept in the
        # file, would come before the person's own in it and, at the next start, be moved over it. Never then, with
        # `replace` or without
        if (why := vault_unreachable()) is not None:
            raise VaultUnreachable(why)
        if not replace and get_secret(name):
            return False
        save_site_password(name, passwords.make())
    return True


class VaultUnreachable(Exception):
    """The computer's password vault is out of use (it failed or didn't answer, locked): what's saved in it can't be
    read, so the desk neither makes, nor shows as none, nor forgets a password until it answers again. Its words are
    vault_unreachable's, for the page."""


def vault_unreachable() -> str | None:
    """Why a password can't be made, shown or forgotten just now, in one plain sentence for the page: the computer's
    password vault is there but out of use (vault.status().down: locked, or not answering). None while it answers, and
    on a computer with no vault at all (the file is the store there). It doesn't ask the vault again: the desk's
    routes do that once a press (vault.try_again). Its way back agrees with the page's notice about the vault
    (vault.DIDNT_ANSWER: "Unlock it, then restart the desk"), shown beside it: a press asks the vault again, and so does
    a restart; the notice names only the restart, since while the vault is out of use the panel offers no Make, Show
    or Forget for a password kept in it (it reads "Can't tell right now"), and a desk's own start is the sure way."""
    from . import vault

    s = vault.status()
    if not s.down:
        return None
    named = f" ({s.name})" if s.name and s.name != "The password vault" else ""
    return (f"Your password vault{named} isn't answering, so the desk can't read the passwords saved in it. Unlock "
            "it, then try again, or restart the desk.")


def forget_secret(name: str) -> bool:
    """The secret `name` forgotten (the phone alerts topic, turned off or replaced on the desk): taken out of the
    computer's password vault and its list of names, and its entry out of secrets.yaml, the rest of the file,
    comments included, as written. Whether there was one. A ValueError when the vault won't let it go."""
    if name != NTFY_TOPIC_NAME:
        raise ValueError(f"not a secret the desk forgets: {name!r}")
    return _forget(name)


def forget_password(name: str) -> bool:
    """A saved password forgotten on the desk's page (its Forget): a job system's, the email app password or the
    Anthropic API key (FORGETTABLE, by its exact name), taken out as forget_secret takes the phone alerts' topic out,
    under the same lock and all or nothing (_forget). Whether there was one. A ValueError for any other name (the
    topic's too: its own card turns it off), or when the vault won't let it go; VaultUnreachable while the vault is out
    of use (it can't take out what it can't reach, and the file's line alone going would leave the vault's to come
    back)."""
    from . import vault

    if not isinstance(name, str) or name not in FORGETTABLE:
        raise ValueError(f"not a password the desk forgets: {name!r}")
    with _SECRETS_LOCK:
        vault.get(name, fresh=True)  # (a vault locked since the last read, found out now)
        if (why := vault_unreachable()) is not None:
            raise VaultUnreachable(why)
        if (path := secrets_path()).exists():
            read_secrets(path)  # (a file that can't be read stops it here, before the vault's is taken out)
        return _forget(name)


def _forget(name: str) -> bool:
    """forget_secret's and forget_password's work, for a name each has checked. All or nothing: the vault's entry goes
    first, then the file's line; should the file's fail (it can't be read or written), the vault's is put back as it
    was, and the failure is raised. The name leaves the vault's list of names only once both are gone."""
    from . import vault

    with _SECRETS_LOCK:
        before = vault.get(name, fresh=True)
        try:
            vault.forget(name)
        except vault.Stuck:
            raise ValueError(f"Your password vault ({vault.status().name}) wouldn't let it go just now (is it "
                             "locked?). Unlock it and try again.") from None
        path = secrets_path()
        try:
            dropped = path.exists() and name in read_secrets(path)
            if dropped:
                _drop_secrets(path, [name])
        except BaseException:
            if before is not None:  # (the vault just answered: it takes its own back)
                with contextlib.suppress(Exception):
                    vault.put(name, before)
            raise
        vault.unlist(name)
        return before is not None or dropped


def set_setting(key: str, value: Any) -> None:
    """profile.yaml's settings.<key> set to `value` from the desk (its Phone alerts card), every other line and comment
    kept as written. A ValueError when there's no profile, or it's laid out so it can't be changed safely."""
    if key not in KNOWN_SETTINGS:
        raise ValueError(f"not a setting: {key!r}")
    path = profile_path()
    with PROFILE_LOCK:  # (read, changed and written as one: two saves at once both kept)
        if not path.exists():
            raise ValueError("Set up your profile first")
        try:
            text = set_yaml_value(path.read_text(encoding="utf-8"), ("settings", key), value)
        except ValueError as e:
            raise ValueError(f"Your profile's settings couldn't be changed here ({e}): set {key} under settings: in "
                             f"{path} yourself") from None
        write_text_atomic(path, text)


# The desk's own changes to profile.yaml (set_setting, the documents' lines) and to answers.yaml: each read, changed and
# written whole under its file's lock, so two at once (two of the page's switches, two threads) never lose one
PROFILE_LOCK = threading.RLock()
ANSWERS_LOCK = threading.RLock()


def _secret_lines(path: Path) -> list[str]:
    old = path.read_text(encoding="utf-8-sig").split("\n") if path.exists() else []
    return [line.rstrip("\r") for line in old if line.strip() or line != ""]


def _without_secrets(lines: list[str], names: list[str]) -> list[str]:
    """secrets.yaml's lines without these entries (each one's line, and any lines continuing it)."""
    kept, skipping = [], False
    for line in lines:
        if any(re.match(rf"{re.escape(name)}\s*:", line) for name in names):
            skipping = True  # drop the old entry and any lines continuing it
            continue
        if skipping and (line.startswith((" ", "\t")) or not line.strip()):
            continue
        skipping = False
        kept.append(line)
    return kept


def _drop_secrets(path: Path, names: list[str]) -> None:
    """Take these entries out of secrets.yaml, the rest of it (comments too) as written. Nothing to do without them."""
    if not path.exists():
        return
    lines = _secret_lines(path)
    kept = _without_secrets(lines, names)
    if kept == lines:
        return
    write_text_atomic(path, "".join(line + "\n" for line in kept))
    path.chmod(0o600)


def move_secrets_to_vault() -> dict[str, int]:
    """At the desk's start: each entry of secrets.yaml into the computer's password vault, where there's one. One at a
    time and all or nothing: written to the vault, read back and compared, and only then taken out of the file, which
    keeps its comments and every entry that didn't move (one the vault refused or gave back otherwise, a value
    continued on lines below it). A line in the file is the newer (the desk saves to the vault and takes the file's
    line out; a line there now was written since, by hand), so it replaces the vault's. An entry that changed or went
    while it moved (a save from the page) is left as it is now. Logs only names and counts, never a value. Returns
    {"moved": n, "kept": m}."""
    import logging

    from . import vault

    log = logging.getLogger(__name__)
    if (moved_from := vault.moved_warning()) is not None:
        log.warning("%s", moved_from)
    with _SECRETS_LOCK:
        return _move_secrets(log)


def _move_secrets(log: Any) -> dict[str, int]:
    from . import vault

    path = secrets_path()
    out = {"moved": 0, "kept": 0}
    if not path.exists() or not vault.status().usable:
        return out
    try:
        lines = _secret_lines(path)
        entries = read_secrets(path)
    except (OSError, ValueError):
        log.warning("secrets.yaml couldn't be read, so nothing in it was moved into the password vault")
        return out
    # (a name whose value goes on below it: read_secrets has its first line alone, which mustn't stand for it)
    continued = {m.group(1) for line, below in zip(lines, lines[1:])
                 if (m := re.match(r"([A-Za-z0-9_]+)[ \t]*:", line)) and below.startswith((" ", "\t"))}
    moved: list[str] = []
    kept: list[str] = []
    for name, value in entries.items():
        try:
            if read_secrets(path).get(name) != value:  # (changed or gone since it was read: left as it is now)
                continue
            ok = name not in continued and vault.put(name, value)
        except (OSError, ValueError):  # (the file unreadable now; a name no secret is kept under in the vault)
            ok = False
        (moved if ok else kept).append(name)
    with contextlib.suppress(OSError, ValueError):  # (only the lines still as they were moved)
        now = read_secrets(path)
        moved = [name for name in moved if now.get(name) == entries[name]]
    if moved:
        try:
            _drop_secrets(path, moved)
        except OSError:
            # (each is in the vault as the file has it, so the next start's move takes them out of the file)
            log.warning("%d saved password(s) went into %s, but secrets.yaml couldn't be rewritten just now",
                        len(moved), vault.status().name)
            return {"moved": 0, "kept": len(entries)}
    if kept:
        log.warning("Moved %d saved password(s) from secrets.yaml into %s; %d stayed in the file (%s)", len(moved),
                    vault.status().name, len(kept), ", ".join(sorted(kept)))
    elif moved:
        log.info("Moved %d saved password(s) from secrets.yaml into %s", len(moved), vault.status().name)
    return {"moved": len(moved), "kept": len(kept)}


def _answers_file() -> dict[str, Any]:
    """answers.yaml as written. Raises ValueError, in plain words, if it doesn't parse."""
    path = answers_path()
    if not path.exists():
        return {}
    # (a copy: what is kept must not change with what a caller does to what it got)
    return copy.deepcopy(_read_once("answers", path, lambda: _parse_answers(path), by_bytes=True))


def _parse_answers(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark is not None else ""
        raise ValueError(f"{path} has a typo{where}, so it's set aside until it's fixed") from e
    if data is not None and not isinstance(data, dict):
        raise ValueError(f"{path} should hold a list under 'answers:'; it's set aside until it's fixed")
    return data or {}


def answers_problem() -> str | None:
    """Why answers.yaml is being ignored, if it is."""
    try:
        _answers_file()
    except (ValueError, OSError) as e:
        return str(e)
    return None


def saved_answers() -> list[dict[str, Any]]:
    """Answers given in the Job Desk. A hand edit that broke the file mustn't stop the
    profile loading (or the desk with it): the file is skipped until it's fixed."""
    try:
        data = _answers_file()
    except (ValueError, OSError):
        return []
    entries = data.get("answers")
    return [a for a in entries if isinstance(a, dict) and a.get("match")] if isinstance(entries, list) else []


def question_pattern(label: str) -> str:
    """A pattern that matches this question's label again, however its spacing and
    required-markers come out ("Are you willing to relocate?*")."""
    text = re.sub(r"\(required\)|\*", " ", label or "", flags=re.I).strip(" :?")
    # (a marker between its words too: "Email * (work)" read again with its star never matched the pattern made
    # without it, so its answer was never used again: a property test of the review of Oct 15's found it)
    return r"(?:\s|\*|\((?i:required)\))+".join(re.escape(w) for w in text.split())


def label_sentences(label: str) -> list[str]:
    """A label's sentences, required-markers and extra spaces gone."""
    text = re.sub(r"\(required\)|\*", " ", label or "", flags=re.I)
    return [s for part in re.split(r"(?<=[.?!])\s+", text) if (s := " ".join(part.split()))]


# A label this short is its own question; a longer one (a notice with a question in it) is told by the one
# sentence that asks, which is at most so long and not so short that it says nothing without the rest
OWN_QUESTION_WORDS = 15
CORE_WORDS = (5, 25)


def question_core(label: str) -> str:
    """The question a long label asks, to remember an answer by: the one sentence ending in "?" when the label
    is longer than a question (Workday's "Use of Your Profile: …" paragraph, worded for each employer, asks
    one thing). Else the whole label, as it was, with its markers gone (issue #112, note 29)."""
    sentences = label_sentences(label)
    whole = " ".join(sentences)
    if len(whole.split()) <= OWN_QUESTION_WORDS:
        return whole
    asks = [s for s in sentences if s.endswith("?")]
    if len(asks) == 1 and CORE_WORDS[0] <= len(asks[0].split()) <= CORE_WORDS[1]:
        return asks[0]
    return whole


_KEY_LINE = r"^(?P<indent>{indent}){key}:(?P<rest>.*)$"


def _value_and_comment(rest: str) -> tuple[str, str]:
    """A key line's value and its trailing comment ("  # e.g. ..."), the comment kept as written: the first " #"
    outside quotes and brackets. A quote opens a quoted value only where one can start (the value's first character,
    or after "[", "{" or ","; after ":" in a flow mapping): an apostrophe inside a plain value (Associate's Degree,
    12 O'Brien St) is a letter. A flow list left open (written over several lines) is a ValueError."""
    quote, depth, escaped, last = "", 0, False, ""
    for i, ch in enumerate(rest):
        if quote:  # (in double quotes a backslash escapes what follows, itself too: "Tech \\" ends at its quote)
            if escaped:
                escaped = False
            elif quote == '"' and ch == "\\":
                escaped = True
            elif ch == quote:
                quote, last = "", ch
            continue
        if ch in "\"'" and (last in ("", "[", "{", ",") or last == ":" and depth):
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "#" and (i == 0 or rest[i - 1] in " \t") and not depth:
            head = rest[:i]
            return head.strip(), rest[len(head.rstrip()):].rstrip()
        if not ch.isspace():
            last = ch
    if depth > 0 or quote:
        raise ValueError("a value written over several lines")
    return rest.strip(), ""


def set_yaml_value(text: str, keys: tuple[str, ...], value: Any) -> str:
    """The YAML text with the value at `keys` (a top-level key; a key under a top-level mapping: ("preferences",
    "locations"); or one a level deeper: ("personal", "address", "city")) set, written on its one line in JSON's
    spelling (which YAML reads: a flow list of quoted strings, true, false); every other line, comments too, stays as
    the person wrote it. A section that isn't there is added (at the end of the file, or at the top of the section it
    goes in). A file laid out so that can't be done safely (a flow mapping, a value over several lines, a key spelled
    another way, a file that doesn't read) is a ValueError, and nothing is changed: the person edits it by hand."""
    if not 1 <= len(keys) <= 3:
        raise ValueError("one key, or up to two sections and a key")
    try:
        before = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError as e:
        raise ValueError(f"it doesn't read as YAML ({str(e).splitlines()[0]})") from e
    if before is None:
        before = {}
    node: Any = before
    for name in keys[:-1]:  # (each section on the way a mapping, or not there yet)
        if not isinstance(node, dict):
            break
        node = node.get(name) or {}
    if not isinstance(before, dict) or not isinstance(node, dict):
        raise ValueError("it isn't laid out as sections of settings")
    bom = "\ufeff" if text.startswith("\ufeff") else ""  # (PowerShell 5 writes one before the first key)
    lines = text[len(bom):].splitlines(keepends=True)
    nl = "\r\n" if "\r\n" in text else "\n"  # (the file's own line ending: Windows' too)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += nl
    written = json.dumps(value, ensure_ascii=False)
    key = keys[-1]
    start, stop, indent = 0, len(lines), ""
    section: dict[str, Any] = before
    for depth, name in enumerate(keys[:-1]):
        head = re.compile(rf"^{re.escape(indent)}{re.escape(name)}:\s*(#.*)?$")
        top = next((i for i in range(start, stop) if head.match(lines[i].rstrip("\r\n"))), None)
        if top is None:
            if name in section:
                raise ValueError(f"its {name} section is written in a way this can't change")
            # (this section, any under it and the value: at the end of the file, or the top of the section it's in)
            added = [f"{indent}{'  ' * i}{k}:{nl}" for i, k in enumerate(keys[depth:-1])]
            added.append(f"{indent}{'  ' * (len(keys) - 1 - depth)}{key}: {written}{nl}")
            where = start if depth else len(lines)
            lines[where:where] = added
            return _checked(text, bom + "".join(lines), keys, value, before)
        section = section.get(name) or {}
        start = top + 1
        # (a section ends at the next line as far out as its own, comments aside)
        stop = next((i for i in range(start, stop) if lines[i].strip() and not lines[i].lstrip().startswith("#")
                     and len(lines[i]) - len(lines[i].lstrip()) <= len(indent)), stop)
        child = next((ln for ln in lines[start:stop] if ln.strip() and not ln.lstrip().startswith("#")), "")
        deeper = child[:len(child) - len(child.lstrip())]
        indent = deeper if len(deeper) > len(indent) else indent + "  "
    pattern = re.compile(_KEY_LINE.format(indent=re.escape(indent), key=re.escape(key)))
    at = next((i for i in range(start, stop) if pattern.match(lines[i].rstrip("\r\n"))), None)
    if at is None:
        if key in section:  # (spelled another way: quoted, a space before its colon; a second one would win)
            raise ValueError(f"its {key} is written in a way this can't change")
        lines.insert(start if len(keys) > 1 else len(lines), f"{indent}{key}: {written}{nl}")
        return _checked(text, bom + "".join(lines), keys, value, before)
    m = pattern.match(lines[at].rstrip("\r\n"))
    assert m is not None
    old, comment = _value_and_comment(m.group("rest"))
    end = at + 1
    if not old:  # a block list (or nothing) under it: its "- " lines, deeper than the key or at its own indent
        while end < stop and (not lines[end].strip() and end + 1 < stop and lines[end + 1].startswith(indent + " ")
                              or lines[end].startswith(indent + " ") or lines[end].startswith(indent + "- ")):
            end += 1
    lines[at:end] = [f"{indent}{key}: {written}{comment}{nl}"]
    return _checked(text, bom + "".join(lines), keys, value, before)


_LIST_MESSAGE = "Your employer list is written in a way the desk can't change: add it there by hand."


def _top_list(text: str, key: str) -> tuple[list[str], str, str, dict[str, Any], int, int, str]:
    """A top-level list's place in a YAML file: the lines (keeping their ends), the file's line ending, a leading BOM,
    what the file reads as, the list's key line, the line just past the list's last line, and the key line's comment.
    A file that doesn't read, or a list written some way other than a block of "- " lines (or empty, or not there),
    is a ValueError."""
    try:
        before = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError as e:
        raise ValueError(_LIST_MESSAGE) from e
    if before is None:
        before = {}
    if not isinstance(before, dict):
        raise ValueError(_LIST_MESSAGE)
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text[len(bom):].splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += nl
    pattern = re.compile(rf"^{re.escape(key)}:(?P<rest>.*)$")
    at = next((i for i, ln in enumerate(lines) if pattern.match(ln.rstrip("\r\n"))), len(lines))
    if at == len(lines):
        if key in before:  # (spelled another way: quoted, indented)
            raise ValueError(_LIST_MESSAGE)
        return lines, nl, bom, before, -1, len(lines), ""
    m = pattern.match(lines[at].rstrip("\r\n"))
    assert m is not None
    try:
        value, comment = _value_and_comment(m.group("rest"))
    except ValueError as e:
        raise ValueError(_LIST_MESSAGE) from e
    end = at + 1
    if value not in ("", "[]"):
        raise ValueError(_LIST_MESSAGE)
    if value == "":
        last = at
        while end < len(lines):
            ln = lines[end]
            if ln.strip() and not ln.lstrip().startswith("#") and not ln[0].isspace() and not ln.startswith("- "):
                break
            if ln.strip() and not ln.lstrip().startswith("#"):
                last = end
            end += 1
        end = last + 1
    return lines, nl, bom, before, at, end, comment


def add_list_item(text: str, key: str, item: Any) -> str:
    """The YAML text with `item` added to the top-level list `key`, as one line ("  - " and the item in JSON's
    spelling, which YAML reads), after the list's last line. A list that is `key: []`, or empty, or not there is made
    a block list holding it; every other line, comments too, stays as written. A list written as a flow list with
    items, or any other layout, is a ValueError ("add it there by hand") and nothing is changed; so is a result that
    doesn't read as the old file plus exactly this item."""
    lines, nl, bom, before, at, end, comment = _top_list(text, key)
    if not isinstance(before.get(key) or [], list):
        raise ValueError(_LIST_MESSAGE)
    written = json.dumps(item, ensure_ascii=False)
    if at == -1:
        lines += [f"{key}:{nl}", f"  - {written}{nl}"]
    else:
        dash = next((ln[:len(ln) - len(ln.lstrip())] for ln in lines[at + 1:end] if ln.lstrip().startswith("- ")), "  ")
        if end == at + 1:  # (empty: `key: []` or nothing under it)
            lines[at] = f"{key}:{comment}{nl}"
        lines.insert(end, f"{dash}- {written}{nl}")
    out = bom + "".join(lines)
    return _checked_list(out, key, before, [*(before.get(key) or []), item])


def drop_list_item(text: str, key: str, name: str) -> str:
    """The YAML text without the one line of the top-level list `key` that the desk added (add_list_item's one-line
    item, JSON, with an `added` field) and that is named `name`. A list left empty is written `key: []`. No such line
    (or the list written another way) is a ValueError, and nothing is changed."""
    lines, nl, bom, before, at, end, comment = _top_list(text, key)
    if at == -1:
        raise ValueError("That employer isn't in the list.")
    hits = []
    for i in range(at + 1, end):
        body = lines[i].strip()
        if not body.startswith("- {"):
            continue
        try:
            item = json.loads(body[2:])
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("name") == name and "added" in item:
            hits.append((i, item))
    if len(hits) != 1:
        raise ValueError("That employer isn't in the list.")
    i, item = hits[0]
    del lines[i]
    if not any(ln.strip() and not ln.lstrip().startswith("#") for ln in lines[at + 1:end - 1]):
        lines[at] = f"{key}: []{comment}{nl}"
    left = list(before.get(key) or [])
    left.remove(item)
    return _checked_list(bom + "".join(lines), key, before, left)


def _checked_list(out: str, key: str, before: dict[str, Any], want_list: list[Any]) -> str:
    try:
        after = yaml.safe_load(out)
    except yaml.YAMLError as e:
        raise ValueError(_LIST_MESSAGE) from e
    want = copy.deepcopy(before)
    want[key] = want_list
    if after != want and not (after == {**want, key: None} and not want_list):
        raise ValueError(_LIST_MESSAGE)
    return out


def _checked(text: str, out: str, keys: tuple[str, ...], value: Any, before: dict[str, Any]) -> str:
    """The new text, when it reads as the old one with only that value changed."""
    try:
        after = yaml.safe_load(out)
    except yaml.YAMLError as e:
        raise ValueError("it couldn't be changed safely") from e
    want = copy.deepcopy(before)
    section = want
    for name in keys[:-1]:
        if not isinstance(section.get(name), dict):
            section[name] = {}
        section = section[name]
    section[keys[-1]] = value
    if after != want:
        raise ValueError("it couldn't be changed safely")
    return out


def avoid_list(values: list[Any]) -> list[str]:
    """Titles to leave out as given (a profile's, the window's, a tool's): each split at a comma, semicolon or bar
    ("Senior, Call Center" is two), its spaces folded, each once (any case) as first written, none empty."""
    out: list[str] = []
    for value in values:
        for part in re.split(r"[,;|]", str(value)):
            said = " ".join(part.split())
            if said and said.casefold() not in {o.casefold() for o in out}:
                out.append(said)
    return out


def listed(value: Any) -> list[Any]:
    """A profile's list as a list, one written as a single value too ("titles: Help Desk Technician"), never its
    letters."""
    return [value] if isinstance(value, (str, int, float)) else list(value or [])


def search_profile_text(places: list[str] | None = None, titles: list[str] | None = None,
                        avoid_titles: list[str] | None = None,
                        kinds: list[str] | None = None) -> tuple[Path, str]:
    """profile.yaml with these places as preferences.locations (where the person looks for work: "Phoenix, AZ",
    "Las Vegas, NV"; Find jobs searches their states, a form asking where they'd like to work gets the first), these
    titles as preferences.titles (the jobs Find jobs looks for) and these as preferences.avoid_titles (the titles to
    leave out; none, in a profile without the key, isn't written there) and these as preferences.job_kinds (the ids of
    the kinds of hourly work the person chose, data/job_kinds.yaml), worked out but not written: a ValueError when
    it can't be."""
    path = profile_path()
    if not path.exists():
        raise ValueError("Set up your profile first.")
    text = path.read_text(encoding="utf-8")
    if places is not None:
        text = set_yaml_value(text, ("preferences", "locations"), places)
    if titles is not None:
        text = set_yaml_value(text, ("preferences", "titles"), titles)
    if kinds is not None:
        known = {k["id"] for k in job_kinds()}
        if any(k not in known for k in kinds):
            raise ValueError("Pick the kinds of hourly work from the ones offered")
        text = set_yaml_value(text, ("preferences", "job_kinds"), list(dict.fromkeys(kinds)))
    if avoid_titles == []:
        try:
            had = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            had = {}
        preferences = had.get("preferences") if isinstance(had, dict) else None
        if not isinstance(preferences, dict) or "avoid_titles" not in preferences:
            avoid_titles = None  # (nothing to clear)
    if avoid_titles is not None:
        text = set_yaml_value(text, ("preferences", "avoid_titles"), avoid_titles)
    return path, text


# how many times a replace refused on Windows is tried, 0.1 s apart
REPLACE_TRIES = 5


def replace_file(tmp: str, target: Path) -> None:
    """os.replace, tried again for half a second: Windows refuses to replace a file another program has open just then
    (another session's desk reading it on its poll), and a moment later it's free (the review of 0.3.210)."""
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(0.1)


def write_text_atomic(path: Path, text: str) -> None:
    """All or nothing (a crash mid-write can't leave half a file), into the file a link points at, through a
    temporary file of its own (two writers never share one)."""
    import tempfile

    target = path.resolve()
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:  # (on Windows its lines end as Windows writes them)
            f.write(text)
        replace_file(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


QUESTION_BANK = PLUGIN_ROOT / "data" / "question_bank.yaml"
HANDLED = PLUGIN_ROOT / "data" / "desk_handled.yaml"
# The kinds of hourly work and their titles: shipped with the plugin only, never a pack member
# (read from here, not through data_file)
JOB_KINDS = PLUGIN_ROOT / "data" / "job_kinds.yaml"


# The data files a list-updates pack may hold, and where it is kept under home() (datapack.py's: set here so this module
# needn't import it). One check names them all: the three fixed files and the lists under lists/ (never
# "semiconductor-az": that list's file is companies.yaml; never a name Windows keeps for a device, "con" or "nul").
# Never the common questions (question_bank.yaml): a new or changed question needs a version.
PACK_FIXED = ("desk_handled.yaml", "companies.yaml", "places.yaml")
PACK_LIST = re.compile(r"lists/([a-z0-9][a-z0-9-]{0,39})\.yaml")
PACK_FOLDER = "data-pack"
_PACK_BUILTIN_LIST = "semiconductor-az"  # (search.BUILTIN_LIST)
_WINDOWS_DEVICES = re.compile(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", re.I)
_PACK_VERSION = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,5}")
_pack_cache: dict[tuple[int, str], tuple[Path, frozenset[str]] | None] = {}


def pack_member(name: Any) -> bool:
    """Is `name` one of the files a pack may hold (exact strings: no path, no other case, nothing new)?"""
    if not isinstance(name, str):
        return False
    if name in PACK_FIXED:
        return True
    found = PACK_LIST.fullmatch(name)
    return found is not None and found[1] != _PACK_BUILTIN_LIST and not _WINDOWS_DEVICES.fullmatch(found[1])


def _version_parts(version: Any) -> tuple[int, ...] | None:
    if not isinstance(version, str) or not _PACK_VERSION.fullmatch(version):
        return None
    return tuple(int(p) for p in version.split("."))


def pack_stamp() -> int | None:
    """When the pack in use was named (current.json's modified time, in ns), or None: what a cache of something read
    from a pack is keyed by."""
    try:
        return (home() / PACK_FOLDER / "current.json").stat().st_mtime_ns
    except (OSError, ValueError):
        return None


def data_stamp() -> tuple[Any, ...]:
    """Changes whenever which data files the desk reads could: a cache of something read from a data file is keyed by it
    (with the file's own modified time). One stat when no pack is in use."""
    if never_submit():
        return ()
    stamp = pack_stamp()
    if stamp is None:
        return (None,)
    try:
        edited = profile_path().stat().st_mtime_ns  # (the switch is in the profile)
    except OSError:
        edited = None
    return (stamp, edited, plugin_version())


def pack_in_use() -> tuple[Path, frozenset[str]] | None:
    """The folder of the list-updates pack that is in use, and the files its manifest names, or None: no pack, a switch
    turned off, the live check or practice by environment, or a pack that isn't for this version. Never raises."""
    if never_submit():
        return None
    try:
        if not Profile.load().settings.data_updates:  # (off means off, whatever is on disk)
            return None
        folder = home() / PACK_FOLDER
        installed = plugin_version()
        key = ((folder / "current.json").stat().st_mtime_ns, installed)
        if key in _pack_cache:
            return _pack_cache[key]
        answer: tuple[Path, frozenset[str]] | None = None
        version = json.loads((folder / "current.json").read_text(encoding="utf-8")).get("version")
        if _version_parts(version) is not None:
            manifest = json.loads((folder / version / "manifest.json").read_text(encoding="utf-8"))
            have, built, needs = (_version_parts(installed), _version_parts(manifest.get("plugin")),
                                  _version_parts(manifest.get("min_plugin")))
            held = manifest.get("files")
            if (have is not None and built is not None and needs is not None and built >= have and needs <= have
                    and isinstance(held, dict)):
                answer = (folder / version, frozenset(n for n in held if pack_member(n)))
        if len(_pack_cache) > 64:
            _pack_cache.clear()
        _pack_cache[key] = answer
        return answer
    except (OSError, ValueError, AttributeError, TypeError, RecursionError):
        return None  # (a profile that doesn't read too: the setting can't be known, so the files that came with it)


def data_file(name: str) -> Path:
    """The data file `name` the desk reads: the one that came with this version (data/<name>), or, for a file a pack may
    hold (pack_member), the one in the list-updates pack in use (datapack.py) when there is one that is for this version
    and holds it. Always the shipped file with JOB_APPLY_NEVER_SUBMIT=1 (the live check, practice by environment, tests:
    the nightly measures the code's own data). Never raises."""
    shipped = PLUGIN_ROOT / "data" / name
    if not pack_member(name):
        return shipped
    use = pack_in_use()
    if use is not None and name in use[1] and (use[0] / name).is_file():
        return use[0] / name
    return shipped


def pack_lists() -> dict[str, Path]:
    """The employer lists the pack in use holds (lists/<name>.yaml), by name; {} with no pack in use, in the live check
    and in practice by environment."""
    use = pack_in_use()
    if use is None:
        return {}
    out: dict[str, Path] = {}
    for member in sorted(use[1]):
        found = PACK_LIST.fullmatch(member)
        if found is not None and (use[0] / member).is_file():
            out[found[1]] = use[0] / member
    return out


def handled_employers() -> set[str]:
    """The employers where the desk goes all the way (data/desk_handled.yaml, or the list-updates pack's newer one: in
    the live check, a test applicant reached the review page there), by name in lower case. A file that can't be read
    names none."""
    path = data_file("desk_handled.yaml")

    def read() -> frozenset[str]:
        with path.open(encoding="utf-8") as f:
            names = (read_yaml(f) or {}).get("employers") or []
        return frozenset(str(n).strip().casefold() for n in names if n)

    try:
        return set(_read_once("handled", path, read))
    except (OSError, yaml.YAMLError, AttributeError):
        return set()


_KIND_ID = re.compile(r"[a-z_]+")


def starter_titles() -> list[str]:
    """The kinds of hourly work's titles that ask for little: every kind's, in the file's order, each once, but the
    file's `needs_more` (a licence or card, a certificate, experience, or driving). Never raises."""
    try:
        kinds, left = _kinds_file()
    except (OSError, ValueError, yaml.YAMLError, AttributeError, TypeError):
        return []
    out: dict[str, str] = {}
    for kind in kinds:
        for title in kind["titles"]:
            if title.casefold() not in left:
                out.setdefault(title.casefold(), title)
    return list(out.values())


def job_kinds() -> list[dict[str, Any]]:
    """The kinds of hourly work (data/job_kinds.yaml, the plugin's own file, never the list-updates pack's): each
    {"id", "label", "titles", "also"}, in the file's order; `also` maps one of the kind's titles to the other ways a
    posting writes it ("Janitor": ["Janitorial"]). An entry without a lowercase id, a label and a list of titles (all
    text, at least one) is left out, as is a second one of an id; a title a kind says twice is there once; whatever
    under `also` isn't text for one of the kind's titles is left out. A file that can't be read names none. Never
    raises, and hands out copies."""
    try:
        kinds = _kinds_file()[0]
    except (OSError, ValueError, yaml.YAMLError, AttributeError, TypeError):
        return []
    return [{**k, "titles": list(k["titles"]), "also": {t: list(w) for t, w in k["also"].items()}} for k in kinds]


def _kinds_file() -> tuple[list[dict[str, Any]], frozenset[str]]:
    """data/job_kinds.yaml as job_kinds() and starter_titles() use it (its kinds, and the titles in its `needs_more`,
    casefolded), read once for both."""
    return _read_once("kinds", JOB_KINDS, _parse_kinds)


def _parse_kinds() -> tuple[list[dict[str, Any]], frozenset[str]]:
    with JOB_KINDS.open(encoding="utf-8") as f:
        data = read_yaml(f) or {}
    more = data.get("needs_more") or []
    left = frozenset(t.strip().casefold() for t in (more if isinstance(more, list) else []) if isinstance(t, str))
    entries = data.get("kinds") or []
    kinds: list[dict[str, Any]] = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        kid, label, titles = e.get("id"), e.get("label"), e.get("titles")
        if not (isinstance(kid, str) and _KIND_ID.fullmatch(kid) and isinstance(label, str) and label.strip()
                and isinstance(titles, list) and titles
                and all(isinstance(t, str) and t.strip() for t in titles)):
            continue
        if any(k["id"] == kid for k in kinds):
            continue
        written: dict[str, str] = {}  # (each title once, as it's first written)
        for t in titles:
            written.setdefault(t.strip().casefold(), t.strip())
        also: dict[str, list[str]] = {}
        given = e.get("also")
        for of, ways in (given.items() if isinstance(given, dict) else ()):
            title = written.get(of.strip().casefold()) if isinstance(of, str) else None
            ways = [w.strip() for w in ([ways] if isinstance(ways, str) else ways if isinstance(ways, list)
                                        else []) if isinstance(w, str) and w.strip()]
            if title:
                also.setdefault(title, []).extend(w for w in ways if w not in also.get(title, []))
        kinds.append({"id": kid, "label": label.strip(), "titles": list(written.values()),
                      "also": {t: w for t, w in also.items() if w}})
    return kinds, left


def desk_setup() -> dict[str, Any]:
    """What the Job Desk's first-run setup recorded in desk.json: {"path": "hourly" | "office" | "technician" | None,
    "resume_given": whether a resume was picked on its page}. Never raises."""
    try:
        saved = json.loads((home() / "desk.json").read_text(encoding="utf-8"))
        path = saved.get("setup_path")
        return {"path": path if path in ("hourly", "office", "technician") else None,
                "resume_given": saved.get("resume_given") is True}
    except (OSError, ValueError, AttributeError):
        return {"path": None, "resume_given": False}


def chosen_kinds(prof: Profile) -> list[str]:
    """The ids of the kinds of hourly work a profile names (preferences.job_kinds, as kind_titles reads them) that the
    plugin has, each once, in the order named."""
    chosen = prof.get("preferences.job_kinds")
    ids = [re.sub(r"[\s-]+", "_", c.strip().casefold())
           for c in ([chosen] if isinstance(chosen, str) else chosen if isinstance(chosen, list) else [])
           if isinstance(c, str)]
    known = {k["id"] for k in job_kinds()}
    return [i for i in dict.fromkeys(ids) if i in known]


def kind_titles(prof: Profile) -> list[str]:
    """The job titles the kinds of hourly work a profile names add (preferences.job_kinds: kinds' ids, in any case,
    with a space or a dash for the underscore, a lone one too): one title of each kind in turn, in the order the
    person named the kinds, so the few titles a search sends cover each kind; none a kind before gave or the person's
    own titles say already. None for a profile that names no kind."""
    chosen = prof.get("preferences.job_kinds")
    ids = [re.sub(r"[\s-]+", "_", c.strip().casefold())
           for c in ([chosen] if isinstance(chosen, str) else chosen if isinstance(chosen, list) else [])
           if isinstance(c, str)]
    if not ids:
        return []
    by_id = {k["id"]: k["titles"] for k in job_kinds()}
    rows = [by_id[i] for i in dict.fromkeys(ids) if i in by_id]
    have = {str(t).strip().casefold() for t in listed(prof.get("preferences.titles"))}
    out = []
    for i in range(max(map(len, rows), default=0)):
        for row in rows:
            if i < len(row) and row[i].casefold() not in have:
                have.add(row[i].casefold())
                out.append(row[i])
    return out


# A bank entry's keys that say when it is asked and what else answers it (question_bank.yaml's head notes): the desk's,
# never the page's
BANK_RULES = ("no_from", "yes_from", "all_of", "minors_only", "hourly_only", "job_held_only", "numeric", "from_profile",
              "no_only")


def _bank_entries() -> list[dict[str, Any]]:
    """data/question_bank.yaml's entries that can be used: an id, a question to ask, a pattern that compiles.
    A bank that can't be read is no bank: the desk goes on without it. Each entry and its lists are the caller's own."""
    try:
        entries = _read_once("bank", QUESTION_BANK, _parse_bank)
    except (OSError, yaml.YAMLError, AttributeError):
        return []
    return [{k: list(v) if isinstance(v, list) else v for k, v in e.items()} for e in entries]


def _parse_bank() -> list[dict[str, Any]]:
    with QUESTION_BANK.open(encoding="utf-8") as f:
        entries = (read_yaml(f) or {}).get("questions") or []
    out = []
    for e in entries:
        if not isinstance(e, dict) or not e.get("id") or not e.get("match") or not e.get("ask"):
            continue
        try:
            re.compile(str(e["match"]))
        except re.error:
            continue
        out.append(e)
    return out


def question_bank() -> list[dict[str, Any]]:
    """The questions most applications ask that a profile doesn't answer (data/question_bank.yaml), each
    with the person's answer from answers.yaml where they gave one ("answer"), and how many of the nightly's
    applications asked it ("seen": the desk's card shows the most asked first)."""
    given = {a.get("bank"): a.get("answer") for a in saved_answers() if a.get("bank")}
    keys = ("id", "ask", "kind", "choices", "match", "example", "seen", "plain", "card_only", *BANK_RULES)
    return [{k: e[k] for k in keys if k in e} | {"answer": given.get(e["id"])} for e in _bank_entries()]


def _current_bank_patterns(saved: list[dict[str, Any]]) -> None:
    """An answer saved on the desk to one of the bank's questions keeps the bank's pattern of that day in
    answers.yaml (save_bank_answer): in memory it takes the bank's pattern of today, so a pattern corrected
    since reaches everyone who answered before (the review of 0.3.175). The file stays the person's."""
    current = {str(e["id"]): str(e["match"]) for e in _bank_entries()}
    for item in saved:
        if isinstance(item.get("bank"), str) and item["bank"] in current:
            item["match"] = current[item["bank"]]


def _keep_in_profile(keys: tuple[str, ...], value: Any) -> None:
    """A common question the profile has a line of its own for (the entry's from_profile): the person's newest answer
    written there too, so the two are one answer. Nothing without a profile, nor over a line the desk can't read as
    one number (a range the person wrote), nor where the line isn't there and the layout has no safe place for it (the
    answer is kept in answers.yaml all the same); a ValueError where a line that is there can't be changed safely."""
    from .autofill import _one_number  # (autofill reads this module)

    path = profile_path()
    with PROFILE_LOCK:
        if not path.exists():
            return
        text = path.read_text(encoding="utf-8")
        had: Any = "?"
        try:
            had = Profile(yaml.safe_load(text) or {}).get(".".join(keys))
            if value in (None, "") and had in (None, "") \
                    or had not in (None, "") and _one_number(had, "hours_per_week") is None:
                return
            text = set_yaml_value(text, keys, None if value in (None, "") else value)
        except (ValueError, yaml.YAMLError) as e:
            if had in (None, ""):
                return
            raise ValueError(f"Your profile couldn't be changed here ({e}): set {keys[-1]} under {keys[0]}: in "
                             f"{path} yourself") from None
        write_text_atomic(path, text)


def save_bank_answer(bank_id: str, answer: Any) -> None:
    """Keep the person's answer to one of the question bank's questions in answers.yaml, with the bank's
    pattern, so it fills every wording of that question at every employer; an empty answer takes it out.
    Everything else in answers.yaml stays."""
    entry = next((e for e in question_bank() if e["id"] == bank_id), None)
    if entry is None:
        raise ValueError(f"No common question {bank_id!r}")
    if isinstance(answer, str):
        answer = answer.strip()
    if entry.get("kind") == "choice" and answer not in (None, "") and answer not in (entry.get("choices") or []):
        raise ValueError(f"{answer!r} isn't one of that question's choices")
    if entry.get("numeric") and answer not in (None, ""):
        from .autofill import _one_number  # (autofill reads this module)

        answer = _one_number(answer, "hours_per_week")
        if answer is None:
            raise ValueError("Type the hours as one number, such as 30.")
    # (an empty answer where none was kept takes away nothing the person wrote in the profile themselves)
    if (path := entry.get("from_profile")) and (
            answer not in (None, "") or any(a.get("bank") == bank_id for a in saved_answers())):
        # (first: a profile that can't be changed keeps both as they were)
        _keep_in_profile(tuple(path.split(".")), answer)
    with ANSWERS_LOCK:  # (read, changed and written as one)
        data = _answers_file()
        old = data.get("answers")
        entries = [a for a in (old if isinstance(old, list) else [])
                   if not (isinstance(a, dict) and a.get("bank") == bank_id)]
        if answer not in (None, ""):
            entries.insert(0, {"match": entry["match"], "answer": answer, "bank": bank_id})
        _write_answers(data, entries)


def forget_records() -> None:
    """Take out every kept answer to a question whose Yes is asked each time (question_bank.yaml's no_only: a felony),
    from the common questions and from cards: the person has just said Yes to one."""
    from .autofill import is_a_record  # (autofill reads this module)

    with ANSWERS_LOCK:
        data = _answers_file()
        old = data.get("answers")
        listed = old if isinstance(old, list) else []
        kept = [a for a in listed if not (isinstance(a, dict) and is_a_record(a))]
        if len(kept) != len(listed):
            _write_answers(data, kept)


# The first-run setup's screen of quick questions: entries of the question bank, each answered and kept as the Common
# questions card keeps it. First the two every kind of work is asked: how the person heard of the job (the most asked of
# all) and when they could start. Then, for hourly work, the plain Yes or No ones its applications ask most (work on
# weekends and holidays, standing, lifting, a uniform, the job's essential functions, and the two a young applicant is
# asked: proof of age and a work permit); for the other kinds, moving and travel. Age is asked on its own screen, and a
# consent (a background check, a drug test) is never here.
SETUP_BASIC = ("heard_about", "start_date", "weekends", "holidays", "stand_long", "lift_50", "uniform",
               "essential_functions", "proof_of_age", "work_permit")
SETUP_BASIC_OTHER = ("heard_about", "start_date", "relocate", "travel")

# The age bracket the setup page asks, as the answers it gives to the question bank's age questions
AGE_BANK = {"under16": {"age_16": "No", "adult": "No", "adult_21": "No"},
            "16-17": {"age_16": "Yes", "adult": "No", "adult_21": "No"},
            "18-20": {"age_16": "Yes", "adult": "Yes", "adult_21": "No"},
            "21": {"age_16": "Yes", "adult": "Yes", "adult_21": "Yes"}}


def save_age_answers(bracket: str) -> None:
    """The age bracket the person picked in the setup, kept as their answers to the bank's age questions (the same
    entries the Common questions card writes, marked `setup_age`): an answer they gave themselves is never replaced; one
    this wrote earlier is, when the bracket changes."""
    wanted = AGE_BANK.get(bracket)
    if wanted is None:
        raise ValueError("Pick one of the age choices")
    bank = {e["id"]: e for e in question_bank()}
    with ANSWERS_LOCK:
        data = _answers_file()
        old = data.get("answers")
        entries = list(old) if isinstance(old, list) else []
        for bank_id, answer in wanted.items():
            if bank_id not in bank:
                continue
            had = next((a for a in entries if isinstance(a, dict) and a.get("bank") == bank_id), None)
            if had is not None and not had.get("setup_age"):
                continue  # (their own answer)
            entries = [a for a in entries if a is not had]
            entries.insert(0, {"match": bank[bank_id]["match"], "answer": answer, "bank": bank_id, "setup_age": True})
        _write_answers(data, entries)


def _write_answers(data: dict[str, Any], entries: list[Any]) -> None:
    ensure_home()
    header = ("# Answers you gave in the Job Desk. Each one fills the same question on later\n"
              "# applications (one with `at:` only at that employer's, as an employee ID there; one\n"
              "# with no answer is a question left empty there, never asked there again);\n"
              "# edit or delete entries freely. profile.yaml's own answers come after these.\n")
    # (all or nothing, through a temporary file of its own: a crash mid-write can't leave half a file, and two writers
    # never share one)
    write_text_atomic(answers_path(), header + yaml.safe_dump({**data, "answers": entries}, sort_keys=False,
                                                              allow_unicode=True))


def save_answer(label: str, answer: Any, source: str = "", at: str = "", matched: str = "",
                section: str = "", study: str = "") -> dict[str, Any]:
    """Remember the answer to a question for every later application that asks it; with `at`, only for those at that
    employer (the person's ID there: autofill.same_employer_as tells the employer), and with no answer (None) that the
    person left it empty there (it isn't asked at that employer again). `matched`: the earlier question's words this
    one was taken to repeat (the person said yes to a suggested answer: similar.py), kept beside it. `section`: the
    form's section the box was under, kept where it's another person's or thing's (an emergency contact's, a
    reference's): the answer is given under that section alone (autofill._answer_bank); "" otherwise, which says the
    box was the person's own.
    `study`: "high_school" where the box asked a high school's field of study (autofill.high_school_study): kept beside
    the same words' answer for anything else, and given to such a box alone.
    Everything else in answers.yaml stays; a file that doesn't parse is left untouched
    (ValueError) rather than overwritten."""
    from .autofill import _asks_how_heard, same_employer_as  # (autofill reads this module)

    match = question_pattern(label)
    if not match:
        raise ValueError("A question needs a label to be remembered")
    with ANSWERS_LOCK:  # (read, changed and written as one)
        data = _answers_file()
        old = data.get("answers")

        def same_scope(a: dict[str, Any]) -> bool:  # kept for every employer, as this one is, or for the same one
            if str(a.get("study") or "") != study:
                return False
            kept_at = str(a.get("at") or "").strip()
            return not kept_at if not at.strip() else same_employer_as(kept_at, at)
        # (the same question answered again replaces its answer, by its pattern or by its words: a pattern written
        # before question_pattern took markers between words is the same question; one kept for an employer alone,
        # only at that employer: another's ID stays)
        listed = old if isinstance(old, list) else []
        replaced = [i for i, a in enumerate(listed)
                    if isinstance(a, dict) and (a.get("match") == match or a.get("question") == label.strip())
                    and same_scope(a)]
        entries = [a for i, a in enumerate(listed) if i not in replaced]
        entry: dict[str, Any] = {"match": match, "answer": answer, "question": label.strip()}
        core = question_core(label)
        if core != " ".join(label_sentences(label)):  # the question in a longer label: asked in other wording around it
            entry["core"] = core
        if source:
            entry["from"] = source
        if at.strip():
            entry["at"] = at.strip()
        if matched.strip():
            entry["matched"] = matched.strip()
        # (kept on every save, "" for the person's own: an entry with none was saved before, and its section unknown)
        entry["section"] = section.strip()
        if study:
            entry["study"] = study
        if not at.strip() and _asks_how_heard(label, listed=True):
            # (a how-heard pick is its employer's: another employer's pick, and an unmarked one, is kept beside it,
            # never replaced or dropped)
            others: list[dict[str, Any]] = []
            for i in replaced:
                for p in [listed[i], *_earlier(listed[i])]:
                    if not isinstance(p.get("answer"), str) or not p["answer"].strip() \
                            or same_employer_as(p.get("from"), source) \
                            or not p.get("from") and p["answer"] == answer:
                        continue
                    pick = {**({"from": p["from"]} if p.get("from") else {}), "answer": p["answer"]}
                    if pick not in others:
                        others.append(pick)
            if others:
                entry["earlier"] = others
        _put_answer(data, replaced, entry, [entry, *entries])
    return entry


def _put_answer(data: dict[str, Any], replaced: list[int], entry: dict[str, Any], want: list[Any]) -> None:
    """answers.yaml with the entries at `replaced` cut out and `entry` put first in its answers: list (`want`, the
    entries as they then are), edited in the file's own text as Change and Forget edit it (_answers_text_edit), so
    the person's comments, the other entries' order and their text stay as written; written only once the new text
    reads as `want`. Where it can't be edited so (no file yet, a flow list), the file is written anew as before
    (_write_answers)."""
    path = answers_path()
    try:
        text = path.read_text(encoding="utf-8")
        for i in sorted(replaced, reverse=True):
            cut = _answers_text_edit(text, i, None)
            if cut is None:
                raise ValueError("not laid out to be edited")
            text = cut
        edited = _answers_text_insert(text, entry) if text.strip() else None
        reads = (yaml.safe_load(edited) or {}) if edited is not None else None
        if edited is not None and reads == {**data, "answers": want}:
            write_text_atomic(path, edited)
            return
    except (OSError, ValueError, yaml.YAMLError):
        pass
    _write_answers(data, want)


def _answers_text_insert(text: str, entry: dict[str, Any]) -> str | None:
    """`text` (answers.yaml) with `entry` as the first of its answers: list, on the line after "answers:" (a comment
    above the entry that was first stays with it), dashed as the list's entries are; "answers:" with it added at the
    end where the file has none. None where the file isn't laid out so (a flow list, a value on the key's line)."""
    root = yaml.compose(text)
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    if root is None:  # (comments alone so far)
        return "".join(lines) + "answers:\n" + _entry_text(entry, 0)
    if not isinstance(root, yaml.MappingNode):
        return None
    pair = next(((k, v) for k, v in root.value if isinstance(k, yaml.ScalarNode) and k.value == "answers"), None)
    if pair is None:
        if root.flow_style:
            return None
        return "".join(lines) + "answers:\n" + _entry_text(entry, 0)
    key, seq = pair
    if isinstance(seq, yaml.SequenceNode) and not seq.flow_style and seq.value:
        first = seq.value[0].start_mark.line
        dash = lines[first].find("-")
        if dash < 0 or lines[first][:dash].strip():
            return None
    elif isinstance(seq, yaml.ScalarNode) and seq.tag == "tag:yaml.org,2002:null" and not seq.value:
        dash = 0  # ("answers:" with nothing under it: its entries forgotten)
    else:
        return None
    after = lines[key.start_mark.line][key.end_mark.column:]
    if key.start_mark.line != key.end_mark.line or not re.fullmatch(r"\s*:\s*(?:#.*)?\n?", after):
        return None  # (anything after "answers:" on its line)
    at = key.start_mark.line + 1
    return "".join(lines[:at]) + _entry_text(entry, dash) + "".join(lines[at:])


def _entry_text(entry: dict[str, Any], dash: int) -> str:
    """One answers: entry as a block list's item, its dash `dash` spaces in, on lines of its own."""
    said = yaml.safe_dump([entry], sort_keys=False, allow_unicode=True, width=10**6)
    return "".join(" " * dash + line for line in said.splitlines(keepends=True))


def answer_id(entry: dict[str, Any]) -> str:
    """An answers.yaml entry's id on the Your answers page: its pattern and its employer together, which is what
    save_answer treats as one entry."""
    study = str(entry.get("study") or "")
    return f"{entry.get('match') or ''}\n{str(entry.get('at') or '').strip()}" + (f"\n{study}" if study else "")


# How a "[employer]" in a kept how-heard pick is shown on the Your answers page, and typed back there
EMPLOYER_SHOWN = "(the employer's name)"


def _earlier(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The picks kept beside a how-heard answer, each from its employer (save_answer)."""
    earlier = entry.get("earlier")
    return [p for p in earlier if isinstance(p, dict)] if isinstance(earlier, list) else []


def _pick_id(entry: dict[str, Any], pick: dict[str, Any]) -> str:
    return f"{answer_id(entry)}\nearlier\n{pick.get('from') or ''}\n{pick.get('answer')}"


def _remembered(data: dict[str, Any]) -> tuple[list[Any], list[int]]:
    """answers.yaml's entries as written, and where in them the remembered answers are: each with a pattern, and none
    of the common questions' (their own card has them)."""
    old = data.get("answers")
    entries = list(old) if isinstance(old, list) else []
    return entries, [i for i, a in enumerate(entries) if isinstance(a, dict) and a.get("match") and not a.get("bank")]


def remembered_answers() -> list[dict[str, Any]]:
    """The answers the person gave on a job's card with "remember" ticked, newest first (as answers.yaml keeps them),
    for the Your answers page: each with its id, question, answer (None for one left empty), the employer it's kept
    for ("" for every one), and whether it's an ID (autofill.remembered_ids: the page hides it until Show). A file
    that doesn't parse is a ValueError."""
    from .autofill import _asks_how_heard  # (autofill reads this module)

    entries, at = _remembered(_answers_file())
    out = []
    for i in at:
        a = entries[i]
        answer = a.get("answer")
        private = _private(a)
        if isinstance(answer, str):
            answer = answer.replace("[employer]", EMPLOYER_SHOWN)
        asked = str(a.get("question") or a.get("match")) + (" (high school)" if a.get("study") == "high_school" else "")
        row = {"id": answer_id(a), "question": asked,
               # (an ID's value never in the list: private_answer gives it, when the person presses Show)
               "answer": None if private else
               answer if answer is None or isinstance(answer, (str, list)) else str(answer),
               "empty": _left_empty(answer), "at": str(a.get("at") or "").strip(), "private": private,
               **({"matched": str(a["matched"])} if a.get("matched") else {})}
        picks = _earlier(a)
        if not row["at"] and _asks_how_heard(str(row["question"]), listed=True):
            row["picked"] = str(a.get("from") or "")
        out.append(row)
        for p in picks:
            out.append({"id": _pick_id(a, p), "question": row["question"], "at": "", "private": False,
                        "empty": False, "answer": str(p.get("answer")).replace("[employer]", EMPLOYER_SHOWN),
                        "picked": str(p.get("from") or "")})
    return out


def _private(entry: dict[str, Any]) -> bool:
    """Whether a remembered answer is an ID (autofill.remembered_ids, as the scrubbers take them out)."""
    from .autofill import remembered_ids  # (autofill reads this module)

    return bool(remembered_ids(Profile({"answers": [entry]})))


def _left_empty(answer: Any) -> bool:
    return answer is None or (isinstance(answer, (str, list)) and not (answer.strip() if isinstance(answer, str)
                                                                      else answer))


def private_answer(entry_id: Any) -> str:
    """The value of the remembered answer with this id, an ID's (the Your answers page's Show): a LookupError for an
    id that names none; a ValueError for one that isn't private (the page has it already) or was left empty. Its
    value is never in what either says."""
    with ANSWERS_LOCK:
        _, entries, i = _named_answer(entry_id)
    entry = entries[i]
    if _left_empty(entry.get("answer")):
        raise ValueError("That answer was left empty.")
    if not _private(entry):
        raise ValueError("That answer isn't hidden: it's on the page already.")
    return str(entry.get("answer"))


def _named_answer(entry_id: Any) -> tuple[dict[str, Any], list[Any], int]:
    """answers.yaml, its entries, and where the remembered answer with this id is in them: a LookupError for an id
    that names none (a common question's among them), a ValueError for a file that doesn't parse."""
    data = _answers_file()
    entries, at = _remembered(data)
    i = next((i for i in at if isinstance(entry_id, str) and answer_id(entries[i]) == entry_id), None)
    if i is None:
        raise LookupError("That answer isn't remembered any more.")
    return data, entries, i


def change_answer(entry_id: Any, answer: Any) -> dict[str, Any]:
    """The remembered answer with this id given a new answer, for the same question and the same employer, where it
    is in the file. Only that entry's answer changes: every other line, comments too, stays as written
    (_edit_answers). One of the picks kept beside a how-heard answer is changed the same way, that pick alone."""
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Type an answer, or press Forget.")
    said = answer.strip().replace(EMPLOYER_SHOWN, "[employer]")
    with ANSWERS_LOCK:
        data = _answers_file()
        if (found := _named_pick(data, entry_id)) is not None:
            entries, i, n = found
            picks = _earlier(entries[i])
            picks[n] = {**picks[n], "answer": said}
            entry = {**entries[i], "earlier": picks}
            _edit_answers(data, entries, i, entry, whole=True)
            return entry
        data, entries, i = _named_answer(entry_id)
        entry = {**entries[i], "answer": said}
        _edit_answers(data, entries, i, entry)
    return entry


def forget_answer(entry_id: Any) -> None:
    """The remembered answer with this id taken out of answers.yaml (the question is asked again the next time a site
    asks it). Every other line, comments too, stays as written (_edit_answers). Of a how-heard answer with picks
    kept beside it, only the one pick named goes."""
    with ANSWERS_LOCK:
        data = _answers_file()
        if (found := _named_pick(data, entry_id)) is not None:
            entries, i, n = found
            picks = _earlier(entries[i])
            del picks[n]
        else:
            data, entries, i = _named_answer(entry_id)
            picks = _earlier(entries[i])
            if not picks:
                _edit_answers(data, entries, i, None)
                return
            first, picks = picks[0], picks[1:]
            entries = list(entries)
            kept = {k: v for k, v in entries[i].items() if k != "from"}
            entries[i] = {**kept, **first}
        entry = {k: v for k, v in entries[i].items() if k != "earlier"}
        if picks:
            entry["earlier"] = picks
        _edit_answers(data, entries, i, entry, whole=True)


def forget_group_pick(label: str, group: str, company: str) -> None:
    """A how-heard or other list answer just kept from this employer that turned out to be a group of entries, not a
    choice: taken out again. Another employer's picks stay."""
    from .autofill import said_alike, same_employer_as  # (autofill reads this module)

    with ANSWERS_LOCK:
        entries, at = _remembered(_answers_file())
        for i in at:
            a = entries[i]
            if a.get("question") == label.strip() and not a.get("at") and same_employer_as(a.get("from"), company) \
                    and said_alike(str(a.get("answer")), group):
                forget_answer(answer_id(a))
                return


def _named_pick(data: dict[str, Any], entry_id: Any) -> tuple[list[Any], int, int] | None:
    """Where the pick kept beside a how-heard answer with this id is: the entries, the entry's place and the pick's
    among its earlier ones; None where the id names no such pick."""
    entries, at = _remembered(data)
    return next(((entries, i, n) for i in at for n, p in enumerate(_earlier(entries[i]))
                 if _pick_id(entries[i], p) == entry_id), None)


def _edit_answers(data: dict[str, Any], entries: list[Any], i: int, entry: dict[str, Any] | None,
                  whole: bool = False) -> None:
    """answers.yaml with its i-th entry's answer changed to `entry`'s (`whole`: the entry written as `entry`; with
    None, that entry gone), edited in the
    file's own text (_answers_text_edit) so the person's comments and layout stay; written only once the new text reads
    as the old one with that change alone. Where it can't be edited so, the file is written anew as before
    (_write_answers: the desk's header, its entries as data)."""
    want = [*entries[:i], *([entry] if entry is not None else []), *entries[i + 1:]]
    path = answers_path()
    try:
        text = path.read_text(encoding="utf-8")
        edited = _answers_text_edit(text, i, entry if whole or entry is None else entry["answer"])
        reads = (yaml.safe_load(edited) or {}) if edited is not None else None
        if isinstance(reads, dict) and "answers" in reads and reads["answers"] is None:
            reads["answers"] = []  # ("answers:" with nothing under it, its last entry forgotten: the empty list it is)
        if edited is not None and reads == {**data, "answers": want}:
            write_text_atomic(path, edited)
            return
    except (OSError, ValueError, yaml.YAMLError):
        pass
    _write_answers(data, want)


def _answers_text_edit(text: str, i: int, answer: str | dict[str, Any] | None) -> str | None:
    """`text` (answers.yaml) with the i-th entry of its answers: list cut out (answer None: from the line its "- "
    begins to its last value's line, those alone) or its answer's value replaced (written as a quoted string), found
    by the nodes' marks; None where the file isn't laid out so (a flow list, an entry sharing a line, no answer key)."""
    root = yaml.compose(text)
    if not isinstance(root, yaml.MappingNode):
        return None
    seq = next((v for k, v in root.value if isinstance(k, yaml.ScalarNode) and k.value == "answers"), None)
    if not isinstance(seq, yaml.SequenceNode) or seq.flow_style or not 0 <= i < len(seq.value):
        return None
    item = seq.value[i]
    if not isinstance(item, yaml.MappingNode) or item.flow_style or not item.value:
        return None
    if isinstance(answer, str):
        value = next((v for k, v in item.value if isinstance(k, yaml.ScalarNode) and k.value == "answer"), None)
        if not isinstance(value, yaml.ScalarNode):
            return None
        start, end = value.start_mark.index, value.end_mark.index
        span = text[start:end]
        # (a block scalar's | or > takes its line's end with it: kept, so the next key stays on its own line)
        tail = span[len(span.rstrip("\n")):] if value.style in ("|", ">") else ""
        return text[:start] + (" " if not span else "") + json.dumps(answer, ensure_ascii=False) + tail + text[end:]
    lines = text.splitlines(keepends=True)
    first = item.start_mark.line
    if item.start_mark.column == 0 or lines[first][:item.start_mark.column].strip() != "-":
        return None  # (its "- " isn't alone before it on its first line)
    # its own last line: the last before the next entry (or the list's end) that isn't blank or a comment. A value
    # ending in a block list ends, by its node, on the next entry's dash; the comment and blank lines above that dash
    # are the next entry's, and stay
    if i + 1 < len(seq.value):
        bound = seq.value[i + 1].start_mark.line
    else:
        end = seq.end_mark
        bound = min(len(lines), end.line + (1 if end.column > 0 else 0))
    last = bound - 1
    while last >= first and (not lines[last].strip() or lines[last].lstrip().startswith("#")):
        last -= 1
    if last < first:
        return None  # (the next entry begins on this one's line)
    new = [_entry_text(answer, lines[first].find("-"))] if answer is not None else []  # (the entry written anew)
    return "".join(lines[:first] + new + lines[last + 1:])

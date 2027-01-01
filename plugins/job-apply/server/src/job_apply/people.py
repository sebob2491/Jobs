"""Who uses the Job Desk on this computer: each person is a folder and a process, and nothing else.

The first person's folder is the usual one, ~/.job-apply. Another's is ~/.job-apply-<name> beside it. People are found
by looking: a folder of that name with a profile.yaml in it is one, made here or by hand, so there is no list to keep in
step. Everything a desk keeps (profile, answers, tracker, queue, browser, passwords) is by its folder, and a process is
one person's from its first line to its last: JOB_APPLY_HOME is never changed in a running one. Going over to somebody
else is another process over their folder (desk_open.open_for, over_the_chosen, relay.py). All this module reads of
another person's is the first name in their profile.

~/.job-apply/person.json holds who was chosen last, for a start that names nobody (the shortcut, a new Claude
session). JOB_APPLY_HOME in the environment wins over it. Where that names any other folder (a test's, the live
check's), there are no people at all."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import NamedTuple

import yaml

from . import config

FILE = "person.json"  # in the usual folder: {"person": the slug of who was chosen last, "" for the first person}
# set by relay.py for the process it starts over another person's folder: that one answers for its folder alone, and who
# Claude works for is the business of the one that started it
SECOND = "JOB_APPLY_SECOND"
MOST_LETTERS = 40  # the longest slug made here
NAME_MOST = 40  # and the most of a name shown
# what never goes along to a process for somebody else: a password or key set in this one's environment is this person's
_THEIR_OWN = re.compile(r"JOB_APPLY_SECRET_|ANTHROPIC_(?:API_KEY|AUTH_TOKEN)$", re.I)

_NAMES: dict[str, tuple[tuple[object, ...], str]] = {}  # (each folder's first name, as its profile last had it)


class Person(NamedTuple):
    """One person. `slug`: what their folder's name ends in ("" for the first person's); `name`: how they are shown."""

    slug: str
    folder: Path
    name: str


def _first_name(folder: Path) -> str:
    """personal.first_name in the folder's profile, on one line; "" where there is none, or it doesn't read."""
    profile = folder / "profile.yaml"
    key = config.file_key(profile)
    kept = _NAMES.get(str(folder))
    if kept is not None and kept[0] == key:
        return kept[1]
    name = ""
    with contextlib.suppress(OSError, ValueError, RecursionError, yaml.YAMLError):
        said = yaml.safe_load(profile.read_text(encoding="utf-8"))
        personal = said.get("personal") if isinstance(said, dict) else None
        first = personal.get("first_name") if isinstance(personal, dict) else None
        if isinstance(first, str):
            name = " ".join("".join(c if c.isprintable() else " " for c in first).split())[:NAME_MOST].strip()
    _NAMES[str(folder)] = (key, name)
    return name


def _own_kind(folder: Path) -> bool:
    """Is this a folder of a second person's, by its name and place: beside the usual one, and really there, not a link
    or a junction that leads elsewhere?"""
    usual = config.usual_home()
    if not folder.name.startswith(f"{usual.name}-") or len(folder.name) <= len(usual.name) + 1:
        return False
    try:
        return (folder.is_dir()
                and os.path.normcase(folder.resolve()) == os.path.normcase(usual.parent.resolve() / folder.name))
    except (OSError, RuntimeError):
        return False


def found() -> list[Person]:
    """Everyone who uses the desk here, the first person first and the others by their folder's name; nobody in a
    process over a folder that is no person's, for the live check, or in one started for a single person (SECOND)."""
    if os.environ.get(SECOND) == "1" or os.environ.get(config.LIVE_TEST_IDENTITY_ENV) == "1":
        return []
    usual, own = config.usual_home(), config.home()
    others = []
    with contextlib.suppress(OSError):
        others = sorted((f for f in usual.parent.glob(f"{usual.name}-*")
                         if _own_kind(f) and (f / "profile.yaml").is_file()), key=lambda f: f.name.lower())
    if not any(config.same_folder(own, f) for f in (usual, *others)):
        if not _own_kind(own):
            return []
        others.append(own)  # (theirs by its name, with its profile yet to be made)
    plain = []
    for folder in (usual, *others):
        slug = folder.name[len(usual.name) + 1:]
        plain.append(Person(slug, folder, _first_name(folder) or (slug[:1].upper() + slug[1:])[:NAME_MOST] or "You"))
    names = [p.name.casefold() for p in plain]
    # (two of one name: each with the folder's own name beside it)
    return [p if names.count(p.name.casefold()) == 1 else p._replace(name=f"{p.name} ({p.folder.name.lstrip('.')})")
            for p in plain]


def here(everyone: list[Person] | None = None) -> Person | None:
    """Whose process this is, or None where there are no people (found)."""
    own = config.home()
    return next((p for p in (found() if everyone is None else everyone) if config.same_folder(p.folder, own)), None)


def set_outside() -> bool:
    """Does the environment say whose folder it is? Then it wins over who was chosen last."""
    return "JOB_APPLY_HOME" in os.environ


def chosen(everyone: list[Person] | None = None) -> tuple[Person | None, str]:
    """Who was chosen last, and what to say where that can't be told: then it is the first person. None where there are
    no people."""
    everyone = found() if everyone is None else everyone
    if not everyone:
        return None, ""
    usual = everyone[0]
    try:
        slug = json.loads((config.usual_home() / FILE).read_text(encoding="utf-8"))["person"]
    except FileNotFoundError:
        return usual, ""
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        slug = None
    if not isinstance(slug, str):
        return usual, (f"Who the Job Desk was last opened for couldn't be read ({FILE}), so this is {usual.name}'s. "
                       "Choose the person again if that isn't who you want.")
    person = next((p for p in everyone if p.slug == slug), None)
    if person is None:
        return usual, (f"The Job Desk was last opened for somebody whose folder is gone, so this is {usual.name}'s. "
                       "Choose the person again if that isn't who you want.")
    return person, ""


def choose(person: Person) -> None:
    """Keep `person` as who was chosen last."""
    usual = config.usual_home()
    usual.mkdir(parents=True, exist_ok=True)
    config.write_text_atomic(usual / FILE, json.dumps({"person": person.slug}))


def matching(said: str, everyone: list[Person]) -> list[Person]:
    """Who `said` may mean: one, where it is somebody's name as shown, their first name, what their folder's name ends
    in or the folder's whole name, in any case. More than one where two share it, never a guess between them."""
    want = " ".join(said.split()).casefold()
    if not want:
        return []
    if shown := [p for p in everyone if p.name.casefold() == want]:
        return shown
    return [p for p in everyone
            if want in {_first_name(p.folder).casefold(), p.slug.casefold(), p.folder.name.casefold(),
                        p.folder.name.lstrip(".").casefold()} - {""}]


def slug_of(typed: str) -> str:
    """What the folder of a person of this name ends in: its letters and digits in plain a to z, its words joined with
    dashes. ValueError, in words for the person, where none can be made of it: never a path, never a name Windows
    keeps."""
    said = " ".join(typed.split())
    if not said:
        raise ValueError("Type the person's first name.")
    if re.search(r"[/\\:\x00]", said) or said.startswith((".", "~")):
        raise ValueError("That isn't a name. Type the person's first name, in letters.")
    plain = unicodedata.normalize("NFKD", said).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.replace("'", "")).strip("-")
    if not slug:
        raise ValueError("Type the name in the letters a to z: it names their folder on this computer.")
    if len(slug) > MOST_LETTERS:
        raise ValueError(f"That name is too long. Type a short one, {MOST_LETTERS} letters at most.")
    if config.WINDOWS_DEVICES.fullmatch(slug):
        raise ValueError(f"A folder can't be called {slug} on Windows. Type the name another way.")
    return slug


def add(typed: str) -> Person:
    """A new person: their folder, as the desk makes its own (config.ensure_home), with nothing of anybody's in it.
    ValueError, in words for the person, where it can't be done."""
    everyone = found()
    if not everyone:
        raise ValueError("This Job Desk runs over a folder of its own, so nobody can be added to it here.")
    slug = slug_of(typed)
    usual = config.usual_home()
    folder = usual.with_name(f"{usual.name}-{slug}")
    if there := [p for p in everyone if p.slug.casefold() == slug]:
        raise ValueError(f"{there[0].name} is here already. Choose them in the list, or add this person by another "
                         "name.")
    if os.path.lexists(folder):
        raise ValueError(f"There is already something called {folder.name} on this computer. Add this person by "
                         "another name.")
    try:
        config.ensure_home(folder)
    except OSError as e:
        raise ValueError(f"The folder for {typed.strip()[:NAME_MOST]} couldn't be made ({type(e).__name__}).") from e
    added = next((p for p in found() if p.slug == slug), None)
    if added is None:
        raise ValueError(f"The folder {folder.name} was made, but it can't be used.")
    return added


def environment(person: Person) -> dict[str, str]:
    """The environment of a process for `person`: this one's, over their folder, and with no password or key that was
    set for somebody else's."""
    theirs = config.same_folder(person.folder, config.home())
    env = {k: v for k, v in os.environ.items() if k != SECOND and (theirs or not _THEIR_OWN.match(k))}
    env["JOB_APPLY_HOME"] = str(person.folder)
    return env


def over_the_chosen(module: str, argv: list[str]) -> int | None:
    """For a program started with no folder named: where the person chosen last isn't the first one, it is run again
    over that person's folder, and what it ended with is given back. None: go on here (the first person, a folder named
    in the environment, or no people). Asked before anything of a folder's is read, as a process is one person's
    throughout."""
    if set_outside():
        return None
    person, problem = chosen()
    if problem:
        print(problem, file=sys.stderr, flush=True)
    if person is None or not person.slug:
        return None
    print(f"This is for {person.name}, chosen last on this computer.", file=sys.stderr, flush=True)
    command = [sys.executable, "-m", module, *argv]
    if sys.platform != "win32":
        os.execve(sys.executable, command, environment(person))
    process = subprocess.Popen(command, env=environment(person))
    while True:  # (Ctrl+C goes to both: the other ends as it should, and is waited for)
        with contextlib.suppress(KeyboardInterrupt):
            return process.wait()

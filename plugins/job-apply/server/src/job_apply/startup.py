"""Starting the Job Desk when the person signs in, so autopilot works after a restart without their opening it.

Windows only, and only the installed copy (JobDeskSetup.exe's): a value named "Job Desk" in the person's own Run key,
holding the shortcut's command with --no-browser. Windows lists it under Startup apps, where the person can turn it off
too; the uninstaller takes that one away. Only the person's switch on the desk adds it; an update that changes the
command has the desk's next start put it right (mend). A second person's folder (a JOB_APPLY_HOME that isn't set for
their whole account, which a Run value can't set) has a value of its own, whose command names the folder (--folder):
each switch starts and removes its own desk alone."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import config, updates

NAME = "Job Desk"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# where Windows notes that the person turned a Run value off under Startup apps (an odd first byte: off)
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
ENVIRONMENT_KEY = "Environment"  # (the person's own environment variables)
PYTHON = "3.13"  # the Python the installer's shortcut names (setup/windows/JobDeskSetup.iss)


def _windows() -> bool:
    return sys.platform == "win32"


def _winreg() -> Any:
    """The registry's module, imported where it's used: only Windows has it."""
    return importlib.import_module("winreg")


def can() -> bool:
    """Whether the desk can be set to start when the person signs in: the installed copy on Windows."""
    return _windows() and updates.installed_copy()


def _signed_in_folder() -> str:
    """The folder a desk started at sign-in uses when its command names none: the person's own JOB_APPLY_HOME (their
    account's environment, HKCU\\Environment) where they set one, else the usual folder."""
    if _windows():
        reg = _winreg()
        with contextlib.suppress(OSError), reg.OpenKey(reg.HKEY_CURRENT_USER, ENVIRONMENT_KEY) as key:
            if said := reg.QueryValueEx(key, "JOB_APPLY_HOME")[0]:
                return os.path.expandvars(str(said))
    return config.USUAL_HOME


def _another_folder() -> str | None:
    """This desk's folder, where a command naming none wouldn't start it."""
    here, plain = (os.path.normcase(Path(p).expanduser().resolve()) for p in (config.home(), _signed_in_folder()))
    return None if here == plain else str(Path(os.path.abspath(config.home())))


def name() -> str:
    """This folder's value in the Run key: NAME for the folder a plain command starts, another's named for it."""
    folder = _another_folder()
    if folder is None:
        return NAME
    mark = hashlib.sha256(os.path.normcase(Path(folder).resolve()).encode("utf-8")).hexdigest()[:8]
    return f"{NAME} ({Path(folder).name} {mark})"


def command() -> str:
    """The installer's "Job Desk" shortcut's command, with --no-browser: the desk starts out of sight."""
    uvw = config.PLUGIN_ROOT.parent / "bin" / "uvw.exe"
    folder = _another_folder()
    return (f'"{uvw}" run --frozen --python {PYTHON} --project "{config.PLUGIN_ROOT / "server"}" '
            "job-apply-desk --no-browser" + (f" --folder {subprocess.list2cmdline([folder])}" if folder else ""))


def is_on() -> bool:
    """Is the desk set to start at sign-in, and not turned off under Windows' Startup apps?"""
    if not can():
        return False
    reg = _winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
            reg.QueryValueEx(key, name())
    except OSError:
        return False
    with contextlib.suppress(OSError, TypeError, IndexError), reg.OpenKey(reg.HKEY_CURRENT_USER, APPROVED_KEY) as key:
        return not reg.QueryValueEx(key, name())[0][0] & 1
    return True


def mend() -> None:
    """At the desk's start: a value the person's switch wrote before an update, whose command isn't today's any more
    (another Python, another folder), is written again. Never added where there is none."""
    if not can():
        return
    reg = _winreg()
    with contextlib.suppress(OSError), reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                                   reg.KEY_QUERY_VALUE | reg.KEY_SET_VALUE) as key:
        if reg.QueryValueEx(key, name())[0] != command():
            reg.SetValueEx(key, name(), 0, reg.REG_SZ, command())


def set_on(on: bool) -> None:
    """The person's switch: write the value, or take it away. Turned on here, a "no" noted under Startup apps goes too,
    as the switch is their newer word. OSError where the registry refuses."""
    if not can():
        raise ValueError("This copy of the Job Desk can't start by itself when you sign in.")
    reg = _winreg()
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
        if on:
            reg.SetValueEx(key, name(), 0, reg.REG_SZ, command())
        else:
            with contextlib.suppress(FileNotFoundError):
                reg.DeleteValue(key, name())
    if on:
        with contextlib.suppress(OSError), reg.OpenKey(reg.HKEY_CURRENT_USER, APPROVED_KEY, 0,
                                                       reg.KEY_SET_VALUE) as key:
            reg.DeleteValue(key, name())

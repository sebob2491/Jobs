"""Starting the Job Desk when the person signs in, so autopilot works after a restart without their opening it.

Windows only, and only the installed copy (JobDeskSetup.exe's): a value named "Job Desk" in the person's own Run key,
holding the shortcut's command with --no-browser. Windows lists it under Startup apps, where the person can turn it off
too; the uninstaller takes it away. Only the person's switch on the desk adds it; an update that changes the command has
the desk's next start put it right (mend). Where two people use the computer it starts the first person's desk alone,
whoever was chosen last (--sign-in), and only on that desk is the switch shown."""

from __future__ import annotations

import contextlib
import importlib
import sys
from typing import Any

from . import config, people, updates

NAME = "Job Desk"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# where Windows notes that the person turned a Run value off under Startup apps (an odd first byte: off)
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
PYTHON = "3.13"  # the Python the installer's shortcut names (setup/windows/JobDeskSetup.iss)


def _windows() -> bool:
    return sys.platform == "win32"


def _winreg() -> Any:
    """The registry's module, imported where it's used: only Windows has it."""
    return importlib.import_module("winreg")


def can() -> bool:
    """Whether the desk can be set to start when the person signs in: the installed copy on Windows, and the first
    person's desk."""
    return _windows() and updates.installed_copy() and not anothers()


def anothers() -> bool:
    """Is this desk a second person's? The one value in the Run key is the first person's."""
    whose = people.here()
    return whose is not None and bool(whose.slug)


def only_the_firsts() -> bool:
    """Is the switch left off the page because this is a second person's desk, where the first's would have it?"""
    return _windows() and updates.installed_copy() and anothers()


def command() -> str:
    """The installer's "Job Desk" shortcut's command, with --no-browser: the desk starts out of sight."""
    uvw = config.PLUGIN_ROOT.parent / "bin" / "uvw.exe"
    return (f'"{uvw}" run --frozen --python {PYTHON} --project "{config.PLUGIN_ROOT / "server"}" '
            "job-apply-desk --no-browser --sign-in")


def is_on() -> bool:
    """Is the desk set to start at sign-in, and not turned off under Windows' Startup apps?"""
    if not can():
        return False
    reg = _winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
            reg.QueryValueEx(key, NAME)
    except OSError:
        return False
    with contextlib.suppress(OSError, TypeError, IndexError), reg.OpenKey(reg.HKEY_CURRENT_USER, APPROVED_KEY) as key:
        return not reg.QueryValueEx(key, NAME)[0][0] & 1
    return True


def mend() -> None:
    """At the desk's start: a value the person's switch wrote before an update, whose command isn't today's any more
    (another Python, another folder), is written again. Never added where there is none."""
    if not can():
        return
    reg = _winreg()
    with contextlib.suppress(OSError), reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                                   reg.KEY_QUERY_VALUE | reg.KEY_SET_VALUE) as key:
        if reg.QueryValueEx(key, NAME)[0] != command():
            reg.SetValueEx(key, NAME, 0, reg.REG_SZ, command())


def set_on(on: bool) -> None:
    """The person's switch: write the value, or take it away. Turned on here, a "no" noted under Startup apps goes too,
    as the switch is their newer word. OSError where the registry refuses."""
    if not can():
        raise ValueError("This copy of the Job Desk can't start by itself when you sign in.")
    reg = _winreg()
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
        if on:
            reg.SetValueEx(key, NAME, 0, reg.REG_SZ, command())
        else:
            with contextlib.suppress(FileNotFoundError):
                reg.DeleteValue(key, NAME)
    if on:
        with contextlib.suppress(OSError), reg.OpenKey(reg.HKEY_CURRENT_USER, APPROVED_KEY, 0,
                                                       reg.KEY_SET_VALUE) as key:
            reg.DeleteValue(key, NAME)

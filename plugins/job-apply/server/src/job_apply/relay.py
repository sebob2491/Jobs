"""Claude's tools for another person who uses this computer (people.py): each call handed whole to a second job-apply
server over that person's folder, and its answer handed back as it came.

A process is one person's from its first line, so this one never reads another's folder nor changes its own. It starts
the plugin's own server again (job-apply-mcp's `main`) with JOB_APPLY_HOME set to theirs, speaks MCP to it over
its input and output as Claude does to this one, and ends it as this one ends. Nothing a call holds or answers is kept
or logged here. server.py decides whose call it is, before anything of this process's own is read (server._for_whom)."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import anyio

from . import people

if TYPE_CHECKING:
    from mcp.client.session import ClientSession
    from mcp.types import CallToolResult

START_SECONDS = 90  # how long the second server is given to start (a cold disk, a virus scanner)
LOOK_SECONDS = 5  # and to say that it's there, before each call: a busy one that says nothing is called all the same
# what the second process runs: job-apply-mcp's own entry (not `-m job_apply.server`, which would load that module
# twice, by two names)
SERVER = "from job_apply.server import main; main()"
_log = logging.getLogger(__name__)


class RelayError(Exception):
    """Why a call for another person came to nothing, in words for Claude to read."""


class Second:
    """The second server for `person`, and the one call after another made of it."""

    def __init__(self, person: people.Person) -> None:
        self.person = person
        self._session: ClientSession | None = None
        self._ending = asyncio.Event()
        self._ready = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._starting = asyncio.Lock()

    async def _serve(self, ready: asyncio.Event, ending: asyncio.Event) -> None:
        """The server's whole life, in one task of its own: its pipes are opened and closed in the same one, whichever
        call came first and whether that was cancelled."""
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        how = StdioServerParameters(
            command=sys.executable, args=["-c", SERVER],
            env={**people.environment(self.person), people.SECOND: "1"}, cwd=self.person.folder)
        try:
            async with stdio_client(how) as (read, write), ClientSession(read, write) as session:
                with anyio.fail_after(START_SECONDS):
                    await session.initialize()
                self._session = session
                ready.set()
                await ending.wait()
        except Exception as e:
            _log.warning("The job-apply server for another person ended (%s)", type(e).__name__)
        finally:
            self._session = None
            ready.set()

    async def _started(self) -> ClientSession:
        """The server's session: the one there is, if it still answers, or a new one's, started once for a call."""
        async with self._starting:
            if self._task is not None:
                await self._ready.wait()  # (one still starting: the call it was started for was cancelled)
            if self._session is not None and await self._answers(self._session):
                return self._session
            await self.stop()
            self._ready, self._ending = asyncio.Event(), asyncio.Event()
            self._task = asyncio.get_running_loop().create_task(self._serve(self._ready, self._ending))
            await self._ready.wait()
            if self._session is None:
                raise RelayError(f"What works for {self.person.name} couldn't be started, so nothing was done. Try "
                                 "again. If it goes on, restart the Claude app.")
            return self._session

    @staticmethod
    async def _answers(session: ClientSession) -> bool:
        """Is the server still there? One that died between two calls is started again, as nothing was asked of it. One
        too busy to say so in time is there."""
        from mcp import MCPError

        with anyio.move_on_after(LOOK_SECONDS):
            try:
                await session.send_ping()
            except (MCPError, OSError):
                return False
        return True

    async def call(self, tool: str, args: dict[str, Any]) -> CallToolResult:
        """`tool` run there with `args`, and its answer as it came, a refusal's too. Cancelled, it is cancelled there.
        RelayError where the server ended before it answered: what was asked may have been done, and is never asked a
        second time."""
        from mcp import MCPError
        from mcp.types import CONNECTION_CLOSED

        session = await self._started()
        try:
            return await session.call_tool(tool, args)
        except MCPError as e:
            if e.error.code != CONNECTION_CLOSED:
                raise
            await self.stop()
            raise RelayError(f"What works for {self.person.name} stopped while it did this, and it may have been done. "
                             "Look first (desk_jobs, list_jobs, or the desk's page) before asking again.") from None

    async def stop(self) -> None:
        """The server ended: its input closed, and it is waited for (mcp's own stop, which ends one that stays)."""
        if self._task is None:
            return
        self._ending.set()
        with suppress(Exception):
            await asyncio.shield(self._task)
        self._task = None


_seconds: dict[str, Second] = {}  # by folder; each lives as long as this process: a desk in it goes on with its jobs


async def call(person: people.Person, tool: str, args: dict[str, Any]) -> CallToolResult:
    """`tool` run for `person` by the server over their folder, started if it isn't there yet."""
    second = _seconds.get(str(person.folder))
    if second is None:
        second = _seconds[str(person.folder)] = Second(person)
    second.person = person  # (their name may have been set up meanwhile)
    return await second.call(tool, args)


async def stop() -> None:
    """Every second server ended."""
    for second in list(_seconds.values()):
        await second.stop()
    _seconds.clear()

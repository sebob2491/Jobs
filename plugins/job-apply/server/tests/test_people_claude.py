"""Claude working for one of two people (server._for_whom, relay.py): every tool goes to the process over that person's
folder, and who it is changes only where Claude says so."""

import asyncio
import json
import os
import sys
import time

import pytest
from conftest import run
from test_people import made
from two_people import RunningDesk, environment, person

from job_apply import people, relay


@pytest.fixture
def home(job_apply_home, monkeypatch):
    """A home folder with Alex's desk in the usual place and Sam's beside it, and this process started for nobody."""
    top = job_apply_home.parent / "home"
    made(top, ".job-apply", "Alex")
    made(top, ".job-apply-sam", "Sam")
    monkeypatch.setenv("HOME", str(top))
    monkeypatch.setenv("USERPROFILE", str(top))
    monkeypatch.delenv("JOB_APPLY_HOME")
    return top


@pytest.fixture
def tools(srv, home, monkeypatch):
    """Every tool as Claude calls it, and what was handed to another person's server in place of running here."""
    monkeypatch.setattr(srv, "_working_for", None)
    handed = []

    async def call(person, tool, args):
        from mcp.types import CallToolResult, TextContent

        handed.append((person.slug, tool, args))
        return CallToolResult(content=[TextContent(type="text", text="{}")], structured_content={"theirs": True})

    monkeypatch.setattr(relay, "call", call)
    found = {fn.__name__: srv._for_whom(fn) for _, fn in srv._TOOLS}
    return found, handed


def test_every_tool_goes_to_the_other_person_before_anything_here_is_read(srv, home, tools, monkeypatch):
    found, handed = tools
    registered = {tool.name for tool in run(srv.mcp.list_tools())}
    assert set(found) == registered and "desk_apply" in registered
    people.choose(people.found()[1])
    monkeypatch.setattr(srv, "tracker", lambda: pytest.fail("this process's own tracker was read"))
    monkeypatch.setattr(srv.browser, "page", lambda *a: pytest.fail("this process's own browser was used"))
    monkeypatch.setattr(srv.config, "ensure_home", lambda *a: pytest.fail("this process's own folder was used"))
    for name in sorted(registered - {"switch_person"}):
        run(found[name]())
    assert [(slug, tool) for slug, tool, _ in handed] == [("sam", n) for n in sorted(registered - {"switch_person"})]


def test_each_answer_says_who_it_was_for_once_there_are_two(srv, home, tools):
    found, handed = tools
    mine = run(found["list_jobs"]())
    assert mine["for"] == "Alex" and not handed
    run(found["switch_person"](person="SAM"))
    said = run(found["list_jobs"]())
    assert said.structured_content == {"for": "Sam", "theirs": True}
    assert json.loads(said.content[0].text) == said.structured_content
    run(found["switch_person"](person="Alex"))
    (home / ".job-apply-sam" / "profile.yaml").unlink()
    assert "for" not in run(found["list_jobs"]())


def test_a_press_on_a_page_never_turns_work_under_way_to_somebody_else(srv, home, tools):
    """Claude hands over a list in two calls, and Sam is chosen on a page between them."""
    found, handed = tools
    assert run(found["desk_jobs"]())["for"] == "Alex"
    people.choose(people.found()[1])
    after = run(found["desk_jobs"]())
    assert after["for"] == "Alex" and "Sam was chosen" in after["for_note"] and "This was for Alex" in after["for_note"]
    assert not handed
    opened = run(found["open_job_desk"](open_browser=False))  # (here it's settled again: whoever was chosen last)
    assert opened.structured_content["for"] == "Sam"
    run(found["desk_apply"](urls=["https://example.com/1"]))
    people.choose(people.found()[0])
    run(found["desk_apply"](urls=["https://example.com/2"]))
    assert [(slug, tool) for slug, tool, _ in handed] == [("sam", "open_job_desk"), ("sam", "desk_apply"),
                                                          ("sam", "desk_apply")]
    assert handed[0][2] == {"open_browser": False}


def test_open_job_desk_takes_the_persons_name(srv, home, tools):
    found, handed = tools
    run(found["open_job_desk"](person="sam"))
    assert handed == [("sam", "open_job_desk", {})] and people.chosen()[0].slug == "sam"
    with pytest.raises(Exception, match="Nobody called 'Kim' uses.*There is: Alex, Sam"):
        run(found["open_job_desk"](person="Kim"))
    assert people.chosen()[0].slug == "sam" and len(handed) == 1


def test_switch_person_says_who_there_are_and_never_guesses(srv, home, tools):
    found, handed = tools
    said = run(found["switch_person"]())
    assert said["now"] == said["for"] == "Alex" and said["people"] == ["Alex", "Sam"]
    made(home, ".job-apply-junior", "Alex")
    with pytest.raises(Exception, match=r"any of these: Alex \(job-apply\), Alex \(job-apply-junior\)"):
        run(found["switch_person"](person="Alex"))
    with pytest.raises(Exception, match="Nobody called 'Kim'"):
        run(found["switch_person"](person="Kim"))
    assert not (home / ".job-apply-kim").exists() and not (home / ".job-apply" / "person.json").exists()
    said = run(found["switch_person"](person="Mary Ann", add=True))
    assert said["for"] == "Mary-ann" and "setup" in said["note"] and said["folder"].endswith(".job-apply-mary-ann")
    # (somebody new of a name that is here already: never the other one's folder, taken for the new one's)
    with pytest.raises(Exception, match="Sam is here already"):
        run(found["switch_person"](person="Sam", add=True))
    assert [p.slug for p in people.found()] == ["", "junior", "mary-ann", "sam"] and not handed
    with pytest.raises(Exception, match="isn't a name"):
        run(found["switch_person"](person="../kim", add=True))


def test_a_folder_gone_since_is_said_and_nothing_is_done(srv, home, tools):
    found, handed = tools
    run(found["switch_person"](person="Sam"))
    (home / ".job-apply-sam").rename(home / "away")
    with pytest.raises(Exception, match="is gone, so nothing was done"):
        run(found["desk_apply"](urls=["https://example.com/1"]))
    assert run(found["switch_person"](person="Alex"))["now"] == "Alex" and not handed


def test_a_choice_that_cannot_be_read_is_said_as_the_desk_opens(srv, home, tools):
    (home / ".job-apply" / "person.json").write_text("{", encoding="utf-8")

    with pytest.raises(ValueError, match="nobody else to work for"):
        run(srv.open_job_desk(person="Sam"))  # (the tool itself never opens one person's for another)
    said = srv._whose_call("open_job_desk", {})
    assert said[0].name == "Alex" and "couldn't be read" in said[2]


def test_a_folder_named_in_the_environment_is_who_claude_works_for(srv, home, tools, monkeypatch, tmp_path):
    found, handed = tools
    people.choose(people.found()[0])
    monkeypatch.setenv("JOB_APPLY_HOME", str(home / ".job-apply-sam"))
    assert run(found["list_jobs"]())["for"] == "Sam" and not handed
    assert srv._whose_call("open_job_desk", {})[0].slug == "sam"  # (whoever was chosen last)
    run(found["switch_person"](person="Alex"))
    run(found["list_jobs"]())
    assert handed == [("", "list_jobs", {})]
    monkeypatch.setenv("JOB_APPLY_HOME", str(made(tmp_path, "anywhere", "Test")))  # (a folder of its own: nobody)
    assert "for" not in run(found["list_jobs"]())
    for tool, args in (("switch_person", {}), ("open_job_desk", {"person": "Sam"})):
        with pytest.raises(Exception, match="nobody else to work for"):
            run(found[tool](**args))


# ------------------------------------------------------------------ the second server, for real
SLOW = """
import asyncio, os
from pathlib import Path
from job_apply import config, server
@server.tool()
async def slow(ends: str) -> None:
    with (config.home() / "slow").open("a", encoding="utf-8") as f:
        f.write("began" + chr(10))
    if ends == "dies":
        os._exit(3)
    try:
        await asyncio.sleep(60)
    finally:
        with (config.home() / "slow").open("a", encoding="utf-8") as f:
            f.write("cancelled" + chr(10))
@server.tool()
def who() -> dict[str, str | int]:
    return {"pid": os.getpid(), "home": str(config.home())}
server.main()
"""


def test_a_second_server_that_dies_is_started_again_and_no_call_is_repeated(home, monkeypatch):
    monkeypatch.setattr(relay, "SERVER", SLOW)
    monkeypatch.setattr(relay, "_seconds", {})
    sam = people.found()[1]
    told = sam.folder / "slow"

    async def go():
        try:
            first = (await relay.call(sam, "who", {})).structured_content
            assert first["home"] == str(sam.folder)
            with pytest.raises(relay.RelayError, match="it may have been done"):
                await relay.call(sam, "slow", {"ends": "dies"})
            assert told.read_text(encoding="utf-8").split() == ["began"]  # (asked once)
            second = (await relay.call(sam, "who", {})).structured_content
            os.kill(second["pid"], 9 if sys.platform != "win32" else 15)  # (and one that dies between two calls)
            await asyncio.sleep(0.5)
            third = (await relay.call(sam, "who", {})).structured_content
            assert len({first["pid"], second["pid"], third["pid"]}) == 3
            # cancelled here, it is cancelled there, and the server goes on
            call = asyncio.ensure_future(relay.call(sam, "slow", {"ends": "never"}))
            while len(told.read_text(encoding="utf-8").split()) < 2:
                await asyncio.sleep(0.05)
            import anyio

            call.cancel()
            with pytest.raises((asyncio.CancelledError, anyio.get_cancelled_exc_class())):
                await call
            for _ in range(100):
                if told.read_text(encoding="utf-8").split()[-1] == "cancelled":
                    break
                await asyncio.sleep(0.05)
            assert told.read_text(encoding="utf-8").split() == ["began", "began", "cancelled"]
            assert (await relay.call(sam, "who", {})).structured_content["pid"] == third["pid"]
            refused = await relay.call(sam, "get_job", {"job_id": 7})
            assert refused.is_error and "No job with id 7" in refused.content[0].text
            return third["pid"]
        finally:
            await relay.stop()

    pid = asyncio.run(go())
    from job_apply.desk_link import _ended

    for _ in range(50):
        if _ended(pid):
            break
        time.sleep(0.1)
    assert _ended(pid)


def test_a_second_server_that_will_not_start_is_said(home, monkeypatch):
    monkeypatch.setattr(relay, "SERVER", "raise SystemExit(1)")
    monkeypatch.setattr(relay, "_seconds", {})

    async def go():
        try:
            with pytest.raises(relay.RelayError, match="couldn't be started, so nothing was done"):
                await relay.call(people.found()[1], "who", {})
        finally:
            await relay.stop()

    asyncio.run(go())


def test_claude_in_a_real_process_works_for_one_and_then_the_other(tmp_path):
    """The plugin's server as Claude starts it, over two people set up with everything different: each answer holds only
    its own person's, and jobs handed over go to that person's own desk."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    top = tmp_path / "home"
    alex, sam = person(top, ".job-apply", "Alex", "Avery"), person(top, ".job-apply-sam", "Sam", "Stone")
    how = StdioServerParameters(command=sys.executable, args=["-c", relay.SERVER], env=environment(top))
    desks = []

    async def go():
        async with stdio_client(how) as (read, write), ClientSession(read, write) as claude:
            await claude.initialize()

            async def ask(tool, **args):
                said = await claude.call_tool(tool, args)
                assert not said.is_error, said.content[0].text
                assert json.loads(said.content[0].text) == said.structured_content
                return said.structured_content

            async def look():
                out = {t: await ask(t) for t in ("setup_status", "get_profile", "list_jobs", "search_area",
                                                 "desk_jobs")}
                out["added"] = await ask("add_job", url="https://jobs.example.invalid/1", title=f"Job {len(asked)}",
                                         company="Example Fab")
                asked.append(out)
                return out

            asked: list[dict] = []
            first = await look()
            switched = await ask("switch_person", person="sam")
            second = await look()
            again = await ask("list_jobs")
            queued = await ask("desk_apply", job_ids=[second["added"]["job"]["id"]])
            back = await ask("switch_person", person="Alex")
            return first, switched, second, again, queued, back, await ask("list_jobs"), await ask("desk_jobs")

    try:
        desks.append(RunningDesk(top, sam))
        desks.append(RunningDesk(top, alex))
        for desk in desks:  # (what is handed over waits: nothing is opened)
            assert desk.post("/api/queue/pause")[0] == 200
        first, switched, second, again, queued, back, hers, her_desk = asyncio.run(go())
    finally:
        sams, alexs = [d.runs() for d in desks]
        for d in desks:
            d.stop()
    assert switched["now"] == "Sam" and back["for"] == "Alex"
    for out, own, other in ((first, "Alex", "Sam"), (second, "Sam", "Alex")):
        for tool, said in out.items():
            assert said["for"] == own, tool
            words = json.dumps({k: v for k, v in said.items() if k not in ("for", "for_note")})
            assert other not in words and f"{other.lower()}@" not in words, (tool, words[:400])
    assert second["setup_status"]["home"] == str(sam) and "sam@example.com" in json.dumps(second["get_profile"])
    assert [j["title"] for j in again["jobs"]] == ["Job 1"] and [j["title"] for j in hers["jobs"]] == ["Job 0"]
    assert queued["for"] == "Sam" and [q["title"] for q in queued["queued"]] == ["Job 1"], queued
    assert [r["title"] for r in sams] == ["Job 1"] and alexs == [] and not her_desk["waiting_their_turn"]

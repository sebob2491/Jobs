"""The link from Claude to a Job Desk running in another process (desk_link): one desk whoever opened it, only the
named tools run there, and its key never reaches Claude."""

import asyncio
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import run

import job_apply.desk as desk_module
from job_apply import config
from job_apply.browser import BrowserUnavailable

PASSWORD = "Wk-saved-pass-4417!"
EMAIL_PASSWORD = "abcdqwerabcdqwer"
TOPIC = "jobdesk-alerts-7f3k9q2m5x8w1z4c"
API_KEY = "sk-ant-test-0000-link"
SECRETS = (PASSWORD, EMAIL_PASSWORD, TOPIC, API_KEY)


def _raw(port, path, key, data=None):
    """The status and raw bytes of a call to the desk on `port`, as any program on this computer would make it."""
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                                     headers={"x-desk-token": key, "content-type": "application/json"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=60) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _call(port, key, tool, args=None):
    return _raw(port, "/api/claude", key, json.dumps({"tool": tool, "args": args or {}}).encode("utf-8"))


def _watch_files():
    return sorted(config.home().glob("desk_watch_*.json"))


_WITH_ITS_BROWSER_OPEN = """
from job_apply import desk, server
start = desk.Desk.start
async def started(self, **how):
    url = await start(self, **how)
    await server.browser.page()
    return url
desk.Desk.start = started
"""


# The page's key is in no file, nor in anything the desk says: for these tests the desk's process writes it down in a
# file of theirs, and each page it opens in another, where nothing really opens
_FOR_THE_TEST = """
import os
from job_apply import desk, window
writes = desk.Desk._write_watch_file
def told(self):
    with open(os.environ["TEST_PAGES_KEY"], "w", encoding="utf-8") as f:
        f.write(self.token)
    writes(self)
desk.Desk._write_watch_file = told
def opened(url, mode):
    with open(os.environ["TEST_OPENED"], "a", encoding="utf-8") as f:
        f.write(url + chr(10))
    return mode
window.open_window = opened
"""


@pytest.fixture
def desks_windows(tmp_path):
    """The address of each page the running desk's own process opened (`running`)."""
    path = tmp_path / "opened-by-the-desk"
    return lambda: path.read_text(encoding="utf-8").split() if path.exists() else []


@pytest.fixture
def running(request, srv, job_apply_home, tmp_path, monkeypatch):
    """A Job Desk run on its own in a second process, as the Start menu's is: its port and its page's key. Given code as
    its parameter, that process runs it first."""
    (job_apply_home / "secrets.yaml").write_text(
        f'workday_password: "{PASSWORD}"\nemail_password: "{EMAIL_PASSWORD}"\n'
        f'ntfy_topic: "{TOPIC}"\nanthropic_api_key: "{API_KEY}"\n', encoding="utf-8")
    monkeypatch.setattr(desk_module, "_desk", None)
    log, told = tmp_path / "desk.log", tmp_path / "pages-key"
    env = {**os.environ, "TEST_PAGES_KEY": str(told), "TEST_OPENED": str(tmp_path / "opened-by-the-desk")}
    with log.open("w", encoding="utf-8") as out:
        desk = subprocess.Popen([sys.executable, "-c",
                                 _FOR_THE_TEST + getattr(request, "param", "") + "from job_apply import desk_open\n"
                                 "raise SystemExit(desk_open.main(['--no-browser', '--port', '0']))\n"],
                                stdout=out, stderr=subprocess.STDOUT, env=env)
    info, key = None, ""
    try:
        for _ in range(600):
            try:
                info = json.loads(_watch_files()[0].read_text(encoding="utf-8"))
                if _raw(info["port"], "/api/safety", info["token"])[0] == 200:
                    break
            except (IndexError, OSError, ValueError):
                pass
            assert desk.poll() is None, log.read_text(encoding="utf-8")
            time.sleep(0.1)
        assert info, log.read_text(encoding="utf-8")
        key = told.read_text(encoding="utf-8")
        yield info["port"], key
    finally:
        if info:
            try:
                _raw(info["port"], "/api/quit", key, b"{}")
                desk.wait(30)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if desk.poll() is None:
            desk.kill()
            desk.wait(30)


@pytest.fixture
def windows_opened(monkeypatch):
    from job_apply import window

    opened: list[str] = []
    monkeypatch.setattr(window, "open_window", lambda url, mode: opened.append(url) or mode)
    return opened


def _link_key():
    """The key in the running desk's watch file."""
    return json.loads(_watch_files()[0].read_text(encoding="utf-8"))["token"]


def test_open_job_desk_has_the_running_desk_open_its_window_and_gives_claude_no_key(srv, running, windows_opened,
                                                                                   desks_windows, caplog):
    port, key = running
    with caplog.at_level("DEBUG"):
        said = run(srv.open_job_desk())
    assert len(_watch_files()) == 1, "a second desk was started"
    assert said["already_open"] is True and said["opened_in_browser"] is True and "url" not in said
    # (the desk opened it, in its own process, with a code: this one never had an address to open)
    assert windows_opened == [] and len(desks_windows()) == 1
    assert desks_windows()[0].startswith(f"http://127.0.0.1:{port}/?c=")
    told = json.dumps(said) + caplog.text
    assert key not in told and _link_key() not in told and "?t=" not in told and "?c=" not in told
    assert all(secret not in told for secret in SECRETS)
    # the watch is this process's own server folder and that desk's watch file
    command = said["emailed_codes"]["watch_command"]
    assert (config.PLUGIN_ROOT / "server").as_posix() in command and _watch_files()[0].as_posix() in command
    assert said["emailed_codes"]["watch_timeout_ms"] == 7_200_000  # (the most the Bash tool lets it run)
    quiet = run(srv.open_job_desk(open_browser=False))
    assert quiet["already_open"] is True and quiet["opened_in_browser"] is False and len(desks_windows()) == 1


def test_the_pages_key_is_in_no_file_and_the_watch_files_is_the_links(running, job_apply_home):
    """Claude's own shell can read every file in the person's folder, the watch file first."""
    port, key = running
    link_key = _link_key()
    assert link_key != key and _raw(port, "/api/claude", link_key)[0] == 200
    assert json.loads(_raw(port, "/api/safety", link_key)[1]) == {"lines": []}  # (a desk is here, and no more)
    assert json.loads(_raw(port, "/api/safety", key)[1])["lines"]
    holding, read = [], 0
    for path in job_apply_home.rglob("*"):
        with contextlib.suppress(PermissionError):  # (a folder; and on Windows the queue's lock, which no one can read)
            read += 1
            if path.is_file() and key.encode() in path.read_bytes():
                holding.append(path.name)
    assert holding == [] and read > 2


@pytest.mark.parametrize("terminal", [False, True])
def test_a_second_start_has_the_desk_open_its_window_and_says_no_key(running, windows_opened, desks_windows, capsys,
                                                                     monkeypatch, terminal):
    """job-apply-desk run again, by the person or as Claude's own terminal may: no address and no key is printed, as it
    knows none."""
    from job_apply import desk_open

    monkeypatch.setattr(desk_open, "on_a_terminal", lambda: terminal)
    port, key = running
    for more in ([], ["--no-browser"]):
        assert desk_open.main(["--port", str(port), *more]) == 0
    said = capsys.readouterr()
    assert said.out.count("The Job Desk is already running.") == 2
    told = said.out + said.err
    assert key not in told and _link_key() not in told and "?c=" not in told and "?t=" not in told
    assert said.out.count("Its window was opened.") == 1
    assert windows_opened == [] and len(desks_windows()) == 1


_WITH_NO_BROWSER_TO_OPEN = "window.open_window = lambda url, mode: ''\n"


@pytest.mark.parametrize("running", [_WITH_NO_BROWSER_TO_OPEN], indirect=True, ids=["nothing opens it"])
def test_the_window_is_said_to_be_opened_only_where_something_opened_it(srv, running, windows_opened, capsys):
    from job_apply import desk_open

    said = run(srv.open_job_desk())
    assert said["already_open"] is True and said["opened_in_browser"] is False
    # (a second Claude too is told how to see it, with the whole command: no shortcut is sure to be there)
    command = f'uv run --project "{config.PLUGIN_ROOT.as_posix()}/server" job-apply-desk'
    assert "close the Claude that opened it" in said["note"] and command in said["note"]
    assert running[1] not in json.dumps(said)
    assert "Look for its window" in run(srv.open_job_desk(open_browser=False))["note"]
    assert desk_open.main(["--port", str(running[0])]) == 0
    # (asked again, that desk never could: what is said has to end in a window or an address)
    out = capsys.readouterr().out
    assert "quit that desk" in out and command in out and windows_opened == []


def _an_older_desks_file(d):
    """The watch file as a desk from before 0.4.106 writes it: the page's key, and nothing that says which it is."""
    (config.home() / f"desk_watch_{d.port}.json").write_text(
        json.dumps({"port": d.port, "token": d.token, "pid": os.getppid()}), encoding="utf-8")


def test_an_older_desks_window_is_opened_as_before(srv, monkeypatch, windows_opened, capsys):
    """Its file has the page's key, and it has no route to open its own window by: a second start and Claude open it
    from their own process, with the code it gives."""
    from job_apply import desk_open

    monkeypatch.setattr(desk_module, "_desk", None)
    d = desk_module.Desk(srv)
    d.applier.start = lambda: None

    async def older(self, request):
        from starlette.responses import PlainTextResponse
        return PlainTextResponse("Not Found", status_code=404)

    monkeypatch.setattr(desk_module.Desk, "window_open_view", older)

    async def go():
        await d.start(port=0, open_browser=False)
        try:
            _an_older_desks_file(d)
            said = await srv.open_job_desk()
            assert await asyncio.to_thread(desk_open.main, ["--port", str(d.port)]) == 0
            monkeypatch.setattr(desk_open, "on_a_terminal", lambda: True)
            assert await asyncio.to_thread(desk_open.main, ["--port", str(d.port), "--no-browser"]) == 0
            return said
        finally:
            await d.stop()

    said = run(go())
    assert said["already_open"] is True and said["opened_in_browser"] is True and d.token not in json.dumps(said)
    assert len(windows_opened) == 2 and all(a.startswith(f"http://127.0.0.1:{d.port}/?c=") for a in windows_opened)
    printed = capsys.readouterr().out
    assert printed.count(d.token) == 1 and f"already running: http://127.0.0.1:{d.port}/?t={d.token}" in printed


def test_an_older_process_meeting_this_desk_finds_it_and_fails_softly_at_its_window(running):
    """What 0.4.105 asks with the key it reads in the watch file: whether a desk is there (else it would start a second
    one), the tools, the watch, and a window's code, which it is refused."""
    from job_apply import desk_open, mailwatch

    port, key = running
    said = json.loads(_watch_files()[0].read_text(encoding="utf-8"))
    assert said["port"] == port and isinstance(said["pid"], int)
    status, lines = _raw(port, "/api/safety", said["token"])
    assert status == 200 and isinstance(json.loads(lines)["lines"], list)
    assert "emailed_codes" in json.loads(_raw(port, "/api/claude", said["token"])[1])
    assert _call(port, said["token"], "mail_requests")[0] == 200
    assert mailwatch.watch(_watch_files()[0], 1)[0] == 0
    assert desk_open.window_address(f"http://127.0.0.1:{port}/?t={said['token']}") is None


def test_the_windows_route_reads_no_address_and_opens_one_window_for_many_asks(srv, monkeypatch, windows_opened):
    clock = [1000.0]
    monkeypatch.setattr(desk_module, "_clock", lambda: clock[0])
    d = desk_module.Desk(srv)
    d.applier.start = lambda: None

    async def go():
        await d.start(port=0, open_browser=False)
        try:
            def asked(body=b"{}"):
                return asyncio.to_thread(_raw, d.port, "/api/window/open", d.link_key, body)

            elsewhere = b'{"url": "https://careers.example.com/", "mode": "x"}'
            said = await asyncio.gather(*(asked(elsewhere) for _ in range(6)))
            first = list(windows_opened)
            clock[0] += desk_module.WINDOW_GAP - 0.1
            said.append(await asked())
            soon = list(windows_opened)
            clock[0] += 0.2
            said.append(await asked())
            return said, first, soon
        finally:
            await d.stop()

    said, first, soon = run(go())
    assert said == [(200, b'{"opened":true}')] * 8, said
    assert len(first) == 1 and soon == first and len(windows_opened) == 2
    assert all(a.startswith(f"http://127.0.0.1:{d.port}/?c=") for a in windows_opened), windows_opened


def test_a_desks_first_window_and_a_second_press_of_the_shortcut_are_one_window(srv, windows_opened):
    d = desk_module.Desk(srv)
    d.applier.start = lambda: None

    async def go():
        await d.start(port=0, open_browser=True)
        try:
            return await asyncio.to_thread(_raw, d.port, "/api/window/open", d.link_key, b"")
        finally:
            await d.stop()

    assert run(go()) == (200, b'{"opened":true}') and len(windows_opened) == 1


# What the link's key is for (desk_link): is a desk here, Claude's tools and its watch, and the desk's own window
_THE_LINKS = {("GET", "/api/safety"), ("GET", "/api/claude"), ("POST", "/api/claude"), ("GET", "/api/mail/wait"),
              ("POST", "/api/window/open")}


def test_the_watch_files_key_is_refused_by_every_route_but_the_links(srv, monkeypatch, windows_opened):
    """Every route of the app's own table, so one added later is asked too: with the watch file's key it answers as with
    none, byte for byte. Refused before anything is read or done, whatever is sent."""
    import httpx
    from starlette.routing import Route

    d = desk_module.Desk(srv)
    d.applier.start = lambda: None
    monkeypatch.setattr(desk_module.webbrowser, "open", lambda url: pytest.fail("a browser was opened"))

    async def go():
        await d.start(port=0, open_browser=False)
        link_key = _link_key()
        try:
            routes = d.app().routes
            assert routes and all(isinstance(route, Route) for route in routes), "a kind of route this test can't walk"
            differ, answered, refused = set(), set(), 0
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{d.port}", trust_env=False, timeout=30) as c:
                for route in routes:
                    path = route.path_format.format(**{
                        name: "1" if type(how).__name__ == "IntegerConvertor" else "show"
                        for name, how in route.param_convertors.items()})
                    for method in sorted(route.methods - {"HEAD"}):
                        if (method, path) in _THE_LINKS:
                            assert (await c.request(method, path)).status_code == 403, path
                            if method == "GET":
                                params = {"wait": 1} if path == "/api/mail/wait" else {}
                                answer = await c.get(path, params=params, headers={"x-desk-token": link_key})
                                assert answer.status_code == 200, path
                            answered.add((method, path))
                            continue
                        for body in (b"{}", b'{"name": "workday_password", "on": true}', b"not json"):
                            sent = {"content": body} if method != "GET" else {}
                            none = await c.request(method, path, **sent)
                            link = await c.request(method, path, headers={"x-desk-token": link_key}, **sent)
                            if (none.status_code, none.content) != (link.status_code, link.content):
                                differ.add((method, path))
                            if path != "/":
                                assert (none.status_code, none.json()) == (403, {"error": "forbidden"}), path
                                refused += 1
                # the page itself is the same file to everyone, and no code or key of the link's trades for its own
                plain = (await c.get("/")).content
                for query in ({"t": link_key}, {"c": link_key}, {"c": link_key, "w": "app"}):
                    page = await c.get("/", params=query)
                    assert (page.status_code, page.content) == (200, plain) and d.token.encode() not in page.content
                cookie = await c.get("/api/state", headers={"cookie": f"desk-token={link_key}"}, params={"t": link_key})
                assert cookie.status_code == 403
            return differ, answered, refused
        finally:
            await d.stop()

    differ, answered, refused = run(go())
    assert differ == set() and answered == _THE_LINKS and refused > 150, (differ, answered, refused)
    assert windows_opened == []


def test_open_job_desks_answer_for_a_desk_of_its_own_holds_no_key(srv, monkeypatch, windows_opened):
    d = desk_module.Desk(srv)
    d.applier.start = lambda: None
    monkeypatch.setattr(desk_module, "_desk", d)

    async def go():
        try:
            return [await srv.open_job_desk(open_browser=opens) for opens in (True, False)]
        finally:
            await d.stop()

    for said in run(go()):
        told = json.dumps(said)
        assert d.token not in told and d.link_key not in told and "url" not in said and "?c=" not in told
    assert len(windows_opened) == 1


def test_a_desk_claude_starts_says_its_window_opened_only_where_something_opened_it(srv, monkeypatch):
    from job_apply import window

    monkeypatch.setattr(window, "find_browser", lambda: None)
    monkeypatch.setattr(window.webbrowser, "open", lambda url: False)
    d = desk_module.Desk(srv)
    d.applier.start = lambda: None
    monkeypatch.setattr(desk_module, "_desk", d)

    async def go():
        try:
            return await srv.open_job_desk()
        finally:
            await d.stop()

    said = run(go())
    assert said["opened_in_browser"] is False and "close the Claude" in said["note"], said
    assert " job-apply-desk" in said["note"] and "uv run --project" in said["note"]


def test_practice_mode_in_claude_alone_is_said_not_to_be_the_desks(srv, job_apply_home, monkeypatch, windows_opened):
    monkeypatch.setattr(desk_module, "_desk", None)
    notes = []
    for said, mine in ((b'{"never_submit": false}', "1"), (b'{"never_submit": true}', "1"),
                       (b'{"never_submit": false}', "0")):
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", mine)
        with _something_on_a_port(said=said) as (port, _):
            _watch_file_for(port)
            notes.append(run(srv.open_job_desk())["note"])
    assert ["the desk that's open is not in it" in note for note in notes] == [True, False, False], notes


def test_a_desk_run_from_a_program_doesnt_print_its_address(running, tmp_path):
    """Its address holds the key, and what reads this may be Claude's."""
    said = (tmp_path / "desk.log").read_text(encoding="utf-8")
    assert "The Job Desk is running." in said and running[1] not in said and "?t=" not in said


def test_the_address_is_printed_on_a_terminal_and_no_stdout_is_no_trouble(monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdout", terminal := Terminal())
    desk_module.say_running("http://127.0.0.1:1/?t=key")
    monkeypatch.setattr(sys, "stdout", None)  # (pythonw's)
    desk_module.say_running("http://127.0.0.1:1/?t=key")
    assert "Job Desk: http://127.0.0.1:1/?t=key" in terminal.getvalue()


def test_the_desk_tools_reach_the_running_desk_and_their_answers_hold_no_secret(srv, running):
    from job_apply import desk_link

    port, key = running
    calls = {"mail_requests": {}, "indeed_requests": {}, "desk_jobs": {}, "desk_apply": {"job_ids": [999]},
             "give_mail": {"job_id": 1, "messages": []}, "give_indeed": {"results": []}}
    assert set(calls) <= desk_link.LINKED and desk_link.LINKED - set(calls) == set()
    for name, args in calls.items():
        status, raw = _call(port, _link_key(), name, args)
        assert status in (200, 400), (name, status, raw)
        for secret in (*SECRETS, key, _link_key()):
            assert secret.encode() not in raw, (name, raw)
    # the MCP server's tools hand their calls to it, and answer as that desk did
    mail = run(srv.mail_requests())
    assert mail["requests"] == [] and "isn't open" not in str(mail["why"])
    assert _watch_files()[0].as_posix() in mail["watch_command"] and mail["watch_timeout_ms"] == 7_200_000
    asked = run(srv.indeed_requests())
    assert asked["request"] is None and "isn't open" not in asked["why"]
    assert run(srv.give_indeed([]))["said"]
    assert run(srv.give_mail(1, []))["job_id"] == 1
    assert len(_watch_files()) == 1
    link = desk_link.find()
    assert link is not None and link.port == port
    assert key not in repr(link) and key not in str(link) and not hasattr(link, "__dict__")


def test_the_route_needs_the_key_and_runs_the_named_tools_alone(srv, running):
    port, key = running
    for wrong in ("", "not-the-key"):
        assert _call(port, wrong, "mail_requests")[0] == 403
        assert _raw(port, "/api/claude", wrong)[0] == 403
    for name in ("open_job_desk", "submit_application", "fill_secret", "autofill", "click", "close_browser",
                 "desk_history", "get_desk", "browser", "__import__", "", None, ["mail_requests"]):
        status, raw = _call(port, key, name)
        assert status == 404 and b"doesn't run that" in raw, (name, status, raw)
    assert _call(port, key, "mail_requests", {"autopilot": True})[0] == 400
    assert _raw(port, "/api/claude", key, b"[1]")[0] == 400
    assert _raw(port, "/api/claude", key, b"{no")[0] == 400
    for odd in (b"[" * 200000, b'{"tool":"give_indeed","args":{"results":' + b"[" * 50000 + b"]" * 50000 + b"}}",
                b'{"tool":"give_mail","args":{"job_id":NaN,"messages":[]}}',
                b'{"tool":"give_mail","args":{"job_id":1e999,"messages":[]}}',
                b'{"tool":"give_mail","args":{"job_id":"\\ud800","messages":[]}}'):
        status, raw = _raw(port, "/api/claude", key, odd)
        assert status == 400 and json.loads(raw)["error"], (odd[:60], status, raw)
    assert _call(port, key, "mail_requests")[0] == 200  # (and the desk goes on)
    # the page's Show still works on this desk, by its own route alone
    shown = _raw(port, "/api/password/show", key, json.dumps({"name": "workday_password"}).encode("utf-8"))
    assert shown[0] == 200 and json.loads(shown[1]) == {"value": PASSWORD}
    for name in ("password_show_view", "/api/password/show", "_show_password"):
        assert _call(port, key, name, {"name": "workday_password"})[0] == 404


def test_a_call_too_long_is_refused_read_only_so_far_and_runs_no_tool(srv, monkeypatch):
    from job_apply import desk_link

    d = desk_module.Desk(srv)
    d.applier.start = lambda: None
    ran = []

    async def give_indeed(results):
        ran.append(len(results))
        return {}

    monkeypatch.setattr(srv, "give_indeed", give_indeed)

    def too_long(megabytes):
        try:
            return _call(d.port, d.token, "give_indeed", {"results": ["x" * (megabytes * 1024 * 1024)]})[0]
        except OSError:  # (cut off while it's still being sent: one past what the desk reads)
            return "cut off"

    def answered_part_way():
        """A call that says it is 50 MB, answered with 4 MB and a little of it read."""
        with socket.create_connection(("127.0.0.1", d.port), timeout=10) as s:
            s.sendall(f"POST /api/claude HTTP/1.1\r\nHost: 127.0.0.1\r\nx-desk-token: {d.token}\r\n"
                      f"Content-Length: {50 * 1024 * 1024}\r\n\r\n".encode() + b" " * (4 * 1024 * 1024 + 1))
            return s.recv(12)

    async def go():
        await d.start(port=0, open_browser=False)
        try:
            out = [await asyncio.to_thread(too_long, size) for size in (2, 9)]
            return out, await asyncio.to_thread(answered_part_way)
        finally:
            await d.stop()

    (long, longer), part_way = run(go())
    assert long == 413 and longer in (413, "cut off") and part_way == b"HTTP/1.1 413" and not ran
    with pytest.raises(desk_link.LinkError, match="too much to hand"):  # (refused before it's sent: no desk is there)
        desk_link.Link(9, "key").call("give_indeed", {"results": ["x" * desk_link.MOST_BYTES]})


def test_a_call_is_answered_only_once_its_body_is_read(srv, running):
    """Refused with its body still on the way, its connection was closed unread, which Windows resets: the caller saw
    no answer (WinError 10053, GitHub's Windows run of Jan 1)."""
    with socket.create_connection(("127.0.0.1", running[0]), timeout=10) as s:
        s.sendall(b"POST /api/claude HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\n\r\n")
        s.settimeout(0.5)
        with pytest.raises(TimeoutError):
            s.recv(100)
        s.settimeout(10)
        s.sendall(b"{}")
        assert s.recv(100).startswith(b"HTTP/1.1 403")


def _tools(srv):
    """The tools as Claude calls them: the wrappers the MCP server registers."""
    return {fn.__name__: fn for _, fn in srv._TOOLS}


@pytest.mark.parametrize("running", [_WITH_ITS_BROWSER_OPEN], indirect=True, ids=["browser open"])
def test_no_tool_starts_a_second_browser_while_the_running_desk_has_its_open(srv, running):
    """Those that only read the page too (page_text and the like), which started one on the same profile, and from
    then on every other tool went on in it; and what a search reads in the browser."""
    port, key = running
    for _ in range(600):  # (the desk answers a moment before its browser is up)
        if json.loads(_raw(port, "/api/claude", key)[1]).get("browser", True):
            break
        time.sleep(0.1)
    tools = _tools(srv)
    for name, args in (("open_application", {"url": "http://127.0.0.1:9/"}), ("click", {"target": "Next"}),
                       ("page_text", {}), ("inspect_form", {}), ("screenshot", {}), ("debug_snapshot", {}),
                       ("click", {"target": "Next"})):
        with pytest.raises(Exception, match="The Job Desk is open and has the browser"):
            run(tools[name](**args))
        assert not srv.browser.is_open, name
    for read in (lambda: srv.browser.background_html("http://127.0.0.1:9/"),
                 lambda: srv.browser.capture_json("http://127.0.0.1:9/", "/api")):
        with pytest.raises(BrowserUnavailable, match="The Job Desk is open and has the browser"):
            run(read())
    assert not srv.browser.is_open


def test_an_idle_desk_leaves_claude_its_browser(srv, running):
    """A desk open with nothing going and its browser never opened: filling by hand in Claude goes on."""
    opened = run(_tools(srv)["open_application"](url="about:blank"))
    assert "error" not in opened and srv.browser.is_open
    run(_tools(srv)["page_text"]())


def test_the_desk_says_its_browser_is_taken_while_it_is_open_or_a_job_is_going(srv, monkeypatch):
    from job_apply.pipeline import Run

    d = desk_module.Desk(srv)
    d.applier.start = lambda: None

    async def go():
        await d.start(port=0, open_browser=False)
        try:
            async def says():
                return json.loads((await asyncio.to_thread(_raw, d.port, "/api/claude", d.token))[1])["browser"]

            said = [await says()]
            d.applier.runs[1] = Run(1, "Technician", "Example Fab", status="running")
            said.append(await says())
            d.applier.runs.clear()
            monkeypatch.setattr(srv.browser, "_ctx", object())
            said.append(await says())
            monkeypatch.setattr(srv.browser, "_ctx", None)
            return [*said, await says()]
        finally:
            await d.stop()

    assert run(go()) == [False, True, True, False]


def test_a_search_goes_on_without_the_boards_the_desks_browser_would_read(srv, job_apply_home, monkeypatch):
    monkeypatch.setattr(desk_module, "_desk", None)
    board = {"company": "Example Board", "kind": "ukg", "config": {"host": "127.0.0.1:9", "tenant": "x", "board": "y"}}

    async def companies(query, *args, on_start, **kwargs):
        on_start({}, [board])
        return {"results": [], "errors": {}, "browser_only": [], "needs_browser": [board], "asked": 1}

    monkeypatch.setattr(srv, "search_companies", companies)
    with _something_on_a_port(said=b'{"browser": true}') as (port, _):
        _watch_file_for(port)
        out = run(srv.search_company_jobs("technician"))
    assert "The Job Desk is open and has the browser" in out["errors"]["Example Board"]
    assert not srv.browser.is_open


def test_a_desk_whose_browser_claude_has_says_what_to_do(srv, monkeypatch):
    """The job's card said the desk "ran into an error" on the employer's site, and to report it."""
    from job_apply import browser as browser_module
    from job_apply.pipeline import Applier

    class Taken:
        async def start(self):
            self.chromium = self
            return self

        async def stop(self):
            pass

        async def launch_persistent_context(self, **options):
            raise browser_module.PlaywrightError("Opening in existing browser session. This usually means that the "
                                                 "profile is already in use by another instance of Chromium.")

    monkeypatch.setattr(browser_module, "async_playwright", Taken)
    job = srv.add_job(url="https://careers.example.com/fab/1", title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            for _ in range(200):
                if r.status not in ("queued", "running"):
                    break
                await asyncio.sleep(0.05)
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert r.status == "failed"
    assert "Claude may have the desk's browser open" in r.reason, r.reason
    assert "ask Claude to close it, then try again" in r.reason and "Details" not in r.reason, r.reason


@pytest.mark.real_waits
def test_every_linked_tool_is_given_longer_than_the_desks_own_longest_wait_in_it():
    from job_apply import desk_link, hand_over, pipeline

    waits = {"mail_requests": 0, "give_mail": pipeline.GIVE_MAIL_WAIT, "indeed_requests": 0, "give_indeed": 0,
             "desk_apply": hand_over.READING_SECONDS, "desk_jobs": 0}
    assert set(waits) == desk_link.LINKED  # (one added says its own here)
    for tool, longest in waits.items():
        assert desk_link.SLOW_ANSWERS.get(tool, desk_link.ANSWER_SECONDS) >= longest + 15, tool


def test_what_a_tool_refuses_is_said_in_its_words_and_other_failures_by_kind_alone(srv, monkeypatch):
    d = desk_module.Desk(srv)
    monkeypatch.setattr(desk_module, "_desk", d)
    d.applier.start = lambda: None
    failure: list[Exception] = []

    async def indeed_requests():
        raise failure[0]

    monkeypatch.setattr(srv, "indeed_requests", indeed_requests)

    async def go():
        await d.start(port=0, open_browser=False)
        try:
            out = []
            for error in (ValueError("No job is waiting for that.\nmore"), AttributeError("private words")):
                failure[:] = [error]
                out.append(await asyncio.to_thread(_call, d.port, d.token, "indeed_requests"))
            return out
        finally:
            await d.stop()

    refused, broken = run(go())
    assert refused[0] == 400 and json.loads(refused[1]) == {"error": "No job is waiting for that."}
    assert broken[0] == 500 and b"AttributeError" in broken[1] and b"private" not in broken[1]


def test_with_no_desk_anywhere_the_tools_say_what_they_said(srv, job_apply_home, monkeypatch):
    monkeypatch.setattr(desk_module, "_desk", None)
    # a watch file left by a desk that is gone
    (job_apply_home / "desk_watch_9.json").write_text('{"port": 9, "token": "left", "pid": 1}', encoding="utf-8")
    assert run(srv.mail_requests())["why"] == "The Job Desk isn't open: open it with open_job_desk()."
    assert "isn't open" in run(srv.indeed_requests())["why"]
    with pytest.raises(ValueError, match="isn't open"):
        run(srv.give_mail(1, []))


@contextmanager
def _something_on_a_port(get=200, post=404, wait=0.0, location="", said=b"{}", about=200, desk=True):
    """Something answering on this computer in a desk's place (`about`: its answer to a GET of /api/claude;
    with `desk` it answers /api/safety as a desk does), and the paths it was asked for."""
    asked: list[str] = []

    class Answer(BaseHTTPRequestHandler):
        def _say(self, status):
            asked.append(self.path)
            told = b'{"lines": [], "problem": null}' if desk and self.path == "/api/safety" else said
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(status)
            if location:
                self.send_header("location", location)
            self.send_header("content-length", str(len(told)))
            self.end_headers()
            self.wfile.write(told)

        def do_GET(self):
            self._say(about if self.path.startswith("/api/claude") else get)

        def do_POST(self):
            time.sleep(wait)
            self._say(post)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1], asked
    finally:
        server.shutdown()
        server.server_close()


def _watch_file_for(port, pid=0):
    """(`pid`: whose it is, another process that is running unless said)"""
    (config.home() / f"desk_watch_{port}.json").write_text(
        json.dumps({"port": port, "token": "a-desks-key", "pid": pid or os.getppid()}), encoding="utf-8")


def test_an_older_desk_is_said_to_be_one_and_no_second_desk_starts(srv, job_apply_home, monkeypatch, windows_opened):
    monkeypatch.setattr(desk_module, "_desk", None)
    monkeypatch.setattr(desk_module, "get_desk", lambda srv: pytest.fail("a second desk was started"))
    with _something_on_a_port(post=404, about=404) as (port, _):
        _watch_file_for(port)
        for ask in (srv.mail_requests, _tools(srv)["page_text"]):  # (nor can it say its browser is free)
            with pytest.raises(Exception, match="is an older version. Press Update now"):
                run(ask())
        said = run(srv.open_job_desk())
    assert said["already_open"] is True and "couldn't open its window" in said["note"] and not windows_opened
    assert "If it was opened from Claude, restart the Claude app." in said["note"]


def test_a_desk_too_busy_to_answer_is_still_the_desk(srv, job_apply_home, monkeypatch, windows_opened):
    """One whose page is held up for a moment counted as none, and a second desk was started beside it."""
    from job_apply import desk_link

    monkeypatch.setattr(desk_module, "_desk", None)
    monkeypatch.setattr(desk_module, "get_desk", lambda srv: pytest.fail("a second desk was started"))
    monkeypatch.setattr(desk_link, "SAFETY_SECONDS", 0.3, raising=False)
    with socket.socket() as held:  # (it takes connections and answers none)
        held.bind(("127.0.0.1", 0))
        held.listen(20)
        port = held.getsockname()[1]
        _watch_file_for(port)
        said = run(srv.open_job_desk())
        assert said["already_open"] is True and said["opened_in_browser"] is False and not windows_opened
        assert "It is busy and didn't answer just now" in said["note"]
        with pytest.raises(Exception, match="The Job Desk is open and has the browser"):
            run(_tools(srv)["page_text"]())
        with _something_on_a_port() as (answers, _):  # (one that answers comes first, whichever file is newer)
            _watch_file_for(answers)
            os.utime(config.home() / f"desk_watch_{answers}.json", (1, 1))
            assert desk_link.find().port == answers
    assert desk_link.find() is None  # (nothing on either port: no desk)


def test_a_desk_that_ended_without_tidying_up_is_none_whatever_has_its_port(srv, job_apply_home, monkeypatch):
    """A killed desk's watch file stays. With another program on its port by then, one that answers nothing or one that
    answers anything, no desk could be opened again, from Claude or from the Start menu."""
    from job_apply import desk_link, desk_open

    monkeypatch.setattr(desk_module, "_desk", None)
    monkeypatch.setattr(desk_link, "SAFETY_SECONDS", 0.3)
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait(30)
    assert desk_link._ended(ended.pid) and desk_link._ended(99_999_996)  # (the last: no such process)
    assert not any(desk_link._ended(pid) for pid in (os.getpid(), os.getppid(), None, "1", True, 0, -1))
    with socket.socket() as held, _something_on_a_port() as (answers, _):
        held.bind(("127.0.0.1", 0))
        held.listen(20)
        for port in (held.getsockname()[1], answers):
            _watch_file_for(port, ended.pid)
            assert desk_link.find() is None and desk_open.running_desk(port) is None, port
            assert desk_link.browser_taken() is None
            _watch_file_for(port)  # (one whose process runs is a desk)
            assert desk_link.find() is not None, port
            (config.home() / f"desk_watch_{port}.json").unlink()


@pytest.mark.parametrize("said", [b"{}", b'{"apiVersion": 6}', b"<html>", b"[]", b""])
def test_another_program_answering_on_the_port_is_no_desk(srv, job_apply_home, monkeypatch, said):
    from job_apply import desk_link

    monkeypatch.setattr(desk_module, "_desk", None)
    with _something_on_a_port(said=said, desk=False) as (port, _):
        _watch_file_for(port)
        assert desk_link.find() is None and desk_link.browser_taken() is None


def test_a_browser_tools_question_doesnt_say_claude_is_linked(running):
    port, key = running
    from job_apply import desk_link

    link = desk_link.at(port)
    assert link.about()["browser"] is False
    assert json.loads(_raw(port, "/api/state", key)[1])["linked"] is False
    link.about(linked=True)
    assert json.loads(_raw(port, "/api/state", key)[1])["linked"] is True


_WITH_NOTHING_BEGUN = """
from job_apply import pipeline
pipeline.Applier.start = lambda self: None
"""


@pytest.mark.parametrize("running", [_WITH_NOTHING_BEGUN], indirect=True, ids=["begins nothing"])
def test_jobs_are_handed_to_the_desk_that_is_running_and_told_of_from_it(srv, running):
    from job_apply import pipeline

    port, key = running
    job = srv.add_job(url="https://jobs.example.com/1", title="Technician", company="Example Fab")["job"]
    indeed = "https://www.indeed.com/viewjob?jk=1"
    said = run(srv.desk_apply(urls=[indeed], job_ids=[job["id"]]))
    assert said["queued"] == [{"job_id": job["id"], "title": "Technician", "company": "Example Fab"}]
    assert [left["url"] for left in said["left_out"]] == [indeed] and "opened" not in said["note"]
    there = run(srv.desk_jobs())
    assert there["open"] is True and there["waiting_their_turn"] == 1 and there["needs_you"] == []
    assert run(srv.desk_jobs(job_id=job["id"]))["status"] == "queued"
    with pytest.raises(ValueError, match="No job with id 999"):
        run(srv.desk_jobs(job_id=999))
    with pytest.raises(ValueError, match="At most 25 jobs"):
        run(srv.desk_apply(job_ids=list(range(1, 27))))
    assert desk_module._desk is None and len(_watch_files()) == 1, "a second desk was started"
    told = json.dumps([said, there])
    assert key not in told and str(port) not in told and all(secret not in told for secret in SECRETS)
    queue = json.loads((config.home() / pipeline.QUEUE_FILE).read_text(encoding="utf-8"))
    assert queue["jobs"] == [{"id": job["id"], "state": "queued"}], queue  # (no "submit", nor autopilot's mark)


@pytest.mark.parametrize("running", [_WITH_NOTHING_BEGUN], indirect=True, ids=["begins nothing"])
def test_claudes_own_browser_is_closed_for_the_desk_only_with_nothing_in_it(srv, running, tmp_path):
    """One browser profile serves both: with Claude's open, the desk couldn't start its own."""
    (tmp_path / "form.html").write_text("<title>Apply</title><input aria-label='Town'>", encoding="utf-8")
    job = srv.add_job(url="https://jobs.example.com/1", title="Technician", company="Example Fab")["job"]

    async def go():
        page = await srv.browser.page()
        await page.goto((tmp_path / "form.html").as_uri())
        await page.fill("input", "Tempe")
        with pytest.raises(ValueError, match="Nothing was handed over: the browser Claude opened still has a page"):
            await srv.desk_apply(job_ids=[job["id"]])
        kept = srv.browser.is_open and await page.input_value("input") == "Tempe"
        there = await srv.desk_jobs()  # (looking needs no browser, and closes none)
        await page.goto("about:blank")
        said = await srv.desk_apply(job_ids=[job["id"]])
        return kept, there, said, srv.browser.is_open

    kept, there, said, still = run(go())
    assert kept and there["waiting_their_turn"] == 0
    assert len(said["queued"]) == 1 and still is False


def test_a_busy_or_older_desk_is_handed_nothing_and_no_second_one_starts(srv, job_apply_home, monkeypatch):
    from job_apply import desk_link

    monkeypatch.setattr(desk_module, "_desk", None)
    with _something_on_a_port(post=404) as (port, asked):
        _watch_file_for(port)
        with pytest.raises(ValueError, match="an older version"):
            run(srv.desk_apply(job_ids=[1]))
        monkeypatch.setattr(desk_link, "find", lambda: desk_link.Link(port, "a-desks-key", busy=True))
        before = len(asked)
        with pytest.raises(ValueError, match="too busy to answer just now. Nothing was handed over"):
            run(srv.desk_apply(job_ids=[1]))
        assert len(asked) == before
    assert desk_module._desk is None


def test_practice_mode_in_claude_alone_is_said_where_jobs_are_handed_over(srv, job_apply_home, monkeypatch):
    from job_apply import desk_link

    monkeypatch.setattr(desk_module, "_desk", None)
    monkeypatch.setattr(desk_link.Link, "call", lambda self, tool, args: {"queued": [], "note": "Queued."})
    notes = []
    for said, mine in ((b'{"never_submit": false}', "1"), (b'{"never_submit": true}', "1"),
                       (b'{"never_submit": false}', "0")):
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", mine)
        with _something_on_a_port(said=said) as (port, _):
            _watch_file_for(port)
            notes.append(run(srv.desk_apply(job_ids=[1]))["note"])
    assert ["not for the desk that's open" in note for note in notes] == [True, False, False], notes


def test_a_desk_that_doesnt_answer_in_time_is_said_to_be_late(srv, job_apply_home, monkeypatch):
    from job_apply import desk_link

    monkeypatch.setattr(desk_module, "_desk", None)
    monkeypatch.setattr(desk_link, "ANSWER_SECONDS", 0.2)
    with _something_on_a_port(post=200, wait=1.0) as (port, _):
        _watch_file_for(port)
        with pytest.raises(Exception, match="didn't answer in 0.2 seconds") as e:
            run(srv.indeed_requests())
    assert "a-desks-key" not in str(e.value)


def test_the_key_goes_nowhere_an_answer_sends_it(srv, job_apply_home, monkeypatch):
    from job_apply import mailwatch

    monkeypatch.setattr(desk_module, "_desk", None)
    with _something_on_a_port() as (elsewhere, reached):
        with _something_on_a_port(post=302, location=f"http://127.0.0.1:{elsewhere}/take") as (port, _):
            _watch_file_for(port)
            with pytest.raises(Exception, match="stopped answering"):
                run(srv.mail_requests())
        with _something_on_a_port(get=302, location=f"http://127.0.0.1:{elsewhere}/take") as (port, _):
            _watch_file_for(port)
            assert mailwatch.watch(config.home() / f"desk_watch_{port}.json", 1)[0] == 1
    assert reached == []


def test_a_desk_on_its_own_keeps_an_indeed_request_once_claude_is_linked(srv, job_apply_home, monkeypatch):
    path = job_apply_home / "profile.yaml"
    import yaml

    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["preferences"] = {**profile["preferences"], "titles": ["Field Service Technician"],
                              "locations": ["Chandler, AZ"]}
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    d = desk_module.Desk(srv)
    d.standalone = True
    d.ask_indeed()
    assert d.indeed_request() is None  # (no Claude to answer it)
    d.claude_linked_at = time.time() - 601
    d.applier.mail_watched_at = time.time() - 601
    d.ask_indeed()
    assert d.indeed_request() is None
    for linked in ("claude_linked_at", "mail_watched_at", "mail_watchers"):
        d.claude_linked_at = d.applier.mail_watched_at = 0.0
        d.applier.mail_watchers = 0
        d.indeed.request = None
        setattr(d if linked == "claude_linked_at" else d.applier, linked, 1 if linked == "mail_watchers"
                else time.time())
        d.ask_indeed()
        assert d.indeed_request() is not None, linked


def _start_file():
    return config.home() / "desk_starting.json"


def test_two_desks_started_at_once_are_one_desk_and_one_window(srv, job_apply_home, tmp_path):
    """The shortcut pressed twice, each before the other's desk answers: both served one, on two ports, over the same
    queue and browser. One wins; the other has it open its window, which it was opening already."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # (each waits for the other to have looked for a desk and found none)
    code = _FOR_THE_TEST + """
import sys, time
from pathlib import Path
from job_apply import desk_link, desk_open
me, other = (Path(os.environ["TEST_LOOKED"] + n) for n in (sys.argv[1], "21"[int(sys.argv[1]) - 1]))
serve = desk.serve
def serve_once_both_looked(*a, **k):
    me.touch()
    while not other.exists():
        time.sleep(0.01)
    return serve(*a, **k)
desk.serve = serve_once_both_looked
raise SystemExit(desk_open.main(["--port", sys.argv[2]]))
"""
    env = {**os.environ, "TEST_PAGES_KEY": str(tmp_path / "key"), "TEST_OPENED": str(tmp_path / "opened"),
           "TEST_LOOKED": str(tmp_path / "looked")}
    logs = [tmp_path / f"desk{n}.log" for n in "12"]
    desks = []
    try:
        for n, log in zip("12", logs, strict=True):
            with log.open("w", encoding="utf-8") as out:
                desks.append(subprocess.Popen([sys.executable, "-c", code, n, str(port)], stdout=out,
                                              stderr=subprocess.STDOUT, env=env))
        for _ in range(600):
            if any(d.poll() is not None for d in desks) or len(_watch_files()) > 1:
                break
            time.sleep(0.1)
        said = [log.read_text(encoding="utf-8") for log in logs]
        assert len(_watch_files()) == 1, ("two desks run", said)
        ended = [n for n, d in enumerate(desks) if d.poll() is not None]
        assert len(ended) == 1 and desks[ended[0]].returncode == 0, said
        assert "already running. Its window was opened." in said[ended[0]], said
        assert len((tmp_path / "opened").read_text(encoding="utf-8").split()) == 1  # (one window for the two presses)
        for _ in range(100):
            if not _start_file().exists():
                break
            time.sleep(0.05)
        assert not _start_file().exists()
        assert _raw(port, "/api/quit", (tmp_path / "key").read_text(encoding="utf-8"), b"{}")[0] == 200
        assert desks[1 - ended[0]].wait(30) == 0
    finally:
        for d in desks:
            if d.poll() is None:
                d.kill()
                d.wait(30)


@pytest.fixture
def clock(monkeypatch):
    from job_apply import desk_link

    at = [1000.0]
    monkeypatch.setattr(desk_link, "_clock", lambda: at[0])
    return at


def test_one_start_at_a_time_has_the_turn_and_gives_it_back(job_apply_home, clock):
    from job_apply import desk_link

    first, second = desk_link.Turn(), desk_link.Turn()
    assert first.take() and not second.take() and not second.take()
    second.give_back()  # (not its own to give)
    assert json.loads(_start_file().read_text(encoding="utf-8")) == {"pid": os.getpid(), "mark": first.mark}
    first.give_back()
    assert not _start_file().exists() and second.take()
    second.give_back()
    assert list(job_apply_home.glob("desk_starting*")) == []


def test_a_turn_whose_file_took_no_words_is_given_back_too(job_apply_home, clock, monkeypatch):
    """On a full disk the file is made and stays empty: left there, it held up each later start for half a minute."""
    from job_apply import desk_link

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(desk_link.json, "dump", full)
        turn = desk_link.Turn()
        assert turn.take() and _start_file().read_text(encoding="utf-8") == ""
    turn.give_back()
    assert not _start_file().exists()


@pytest.mark.parametrize("whose", ["ended", "this pid, before"])
def test_a_start_that_ended_holds_nothing_up(job_apply_home, clock, whose):
    """Killed, or shut down on, as it started: its file is let go by its pid, one this process has been given since
    too, as no turn here is of that mark."""
    from job_apply import desk_link

    if whose == "ended":
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait(30)
    _start_file().write_text(json.dumps({"pid": ended.pid if whose == "ended" else os.getpid(), "mark": "old"}),
                             encoding="utf-8")
    turn = desk_link.Turn()
    assert not turn.take() and turn.take() and turn.held  # (let go at the first look, its own at the next)
    turn.give_back()


@pytest.mark.parametrize("said", [None, "", "{}", "[1]"])
def test_a_start_that_runs_and_never_finishes_is_waited_on_so_long_and_no_longer(job_apply_home, clock, said):
    """(A file that says nothing too: its maker ended before it wrote in it, or another program has that pid.)"""
    from job_apply import desk_link

    _start_file().write_text(json.dumps({"pid": os.getppid(), "mark": "hung"}) if said is None else said,
                             encoding="utf-8")
    turn = desk_link.Turn()
    assert not turn.take()
    clock[0] += desk_link.START_WAIT - 1
    assert not turn.take() and _start_file().exists()
    clock[0] += 1
    assert not turn.take() and turn.take() and turn.held
    turn.give_back()


def test_a_folder_that_takes_no_file_and_one_left_in_the_way_keep_no_desk_from_starting(job_apply_home, clock,
                                                                                        monkeypatch):
    from job_apply import desk_link

    def refuses(*a, **k):
        raise PermissionError(13, "Access is denied")

    with monkeypatch.context() as m:
        m.setattr(desk_link.os, "open", refuses)
        turn = desk_link.Turn()
        assert not turn.take()  # (Windows says the same of a file another start is just giving up)
        clock[0] += desk_link.NO_FILE_WAIT
        assert turn.take() and not turn.held
        turn.give_back()
    # a start that ended as it was taking another's file away, both files left
    _start_file().write_text('{"pid": 99999996, "mark": "old"}', encoding="utf-8")
    _start_file().with_suffix(".over").touch()
    turn, looks = desk_link.Turn(), 0
    while not turn.take():
        clock[0] += 1
        looks += 1
        assert looks <= 3 * desk_link.START_WAIT
    turn.give_back()
    assert list(job_apply_home.glob("desk_starting*")) == []  # (and the next start meets nothing in its way)


def test_of_two_starts_that_see_the_same_dead_one_the_second_leaves_the_firsts_file(job_apply_home, clock, monkeypatch):
    from job_apply import desk_link

    _start_file().write_text('{"pid": 99999996, "mark": "old"}', encoding="utf-8")
    first, second = desk_link.Turn(), desk_link.Turn()
    ended = desk_link._ended

    def meanwhile(pid):  # (the second has read whose it is; before it acts, the first lets it go and has its turn)
        monkeypatch.setattr(desk_link, "_ended", ended)
        assert not first.take() and first.take() and first.held
        return True

    monkeypatch.setattr(desk_link, "_ended", meanwhile)
    assert not second.take() and not second.take() and not second.held
    assert json.loads(_start_file().read_text(encoding="utf-8"))["mark"] == first.mark
    first.give_back()


@pytest.mark.parametrize("ask", ["open_job_desk", "desk_apply"])
def test_claude_waits_for_a_desk_that_is_being_started_and_uses_that_one(srv, job_apply_home, monkeypatch, ask):
    from job_apply import desk_link

    monkeypatch.setattr(desk_module, "_desk", None)
    monkeypatch.setattr(desk_module, "get_desk", lambda srv: pytest.fail("a second desk was started"))
    monkeypatch.setattr(desk_link, "START_LOOK", 0, raising=False)
    link = desk_link.Link(1, "a-desks-key")
    looks = []

    def find():
        looks.append(1)
        return link if len(looks) > 4 else None  # (the other process's desk, found once it has started)

    monkeypatch.setattr(desk_link, "find", find)
    monkeypatch.setattr(desk_link.Link, "open_window", lambda self: True, raising=False)
    monkeypatch.setattr(desk_link.Link, "about", lambda self, linked=False: {"emailed_codes": None})
    monkeypatch.setattr(desk_link.Link, "call", lambda self, tool, args: {"queued": [1], "note": "Queued."})
    _start_file().write_text(json.dumps({"pid": os.getppid(), "mark": "theirs"}), encoding="utf-8")
    if ask == "open_job_desk":
        said = run(srv.open_job_desk())
        assert said["already_open"] is True and said["opened_in_browser"] is True
    else:
        assert run(srv.desk_apply(job_ids=[1]))["queued"] == [1]
    assert json.loads(_start_file().read_text(encoding="utf-8"))["mark"] == "theirs"  # (not this one's to take away)


@pytest.mark.parametrize("ask", ["open_job_desk", "desk_apply"])
def test_a_desk_here_that_couldnt_start_is_let_go_once_another_runs(srv, job_apply_home, monkeypatch, ask):
    """Claude's process kept its own, which had failed to start: desk_jobs told of that one, empty, not of the one the
    person was looking at."""
    from job_apply import desk_link

    monkeypatch.setattr(desk_module, "_desk", desk_module.Desk(srv))
    monkeypatch.setattr(desk_link, "find", lambda: desk_link.Link(1, "a-desks-key"))
    monkeypatch.setattr(desk_link.Link, "open_window", lambda self: True)
    monkeypatch.setattr(desk_link.Link, "about", lambda self, linked=False: {"emailed_codes": None})
    monkeypatch.setattr(desk_link.Link, "call", lambda self, tool, args: {"queued": [1], "note": "Queued."})
    run(srv.open_job_desk() if ask == "open_job_desk" else srv.desk_apply(job_ids=[1]))
    assert desk_module._desk is None


def test_a_watch_file_another_start_is_reading_is_written_all_the_same(srv, job_apply_home, monkeypatch):
    """Windows refuses to take a file away while another program reads it: the desk then wrote none, no start could
    find it, and a second desk could start."""
    d = desk_module.Desk(srv)
    d.port = 8765
    path = desk_module.watch_path(d.port)
    path.write_text("{}", encoding="utf-8")
    unlink, refused = type(path).unlink, []

    def busy(self, *a, **k):
        if self == path and len(refused) < 2:
            refused.append(1)
            raise PermissionError(13, "in use")
        return unlink(self, *a, **k)

    monkeypatch.setattr(type(path), "unlink", busy)
    d._write_watch_file()
    assert json.loads(path.read_text(encoding="utf-8"))["token"] == d.link_key and len(refused) == 2


def test_a_quit_is_answered_once_what_was_sent_is_read(srv, job_apply_home):
    """The Windows check of Jan 1: the desk answered and stopped with the call's body unread, and Windows reset the
    connection, so the caller saw no answer."""
    from types import SimpleNamespace

    d = desk_module.Desk(srv)
    d.standalone = True
    read = []

    async def body():
        read.append(d.quitting.is_set())
        return b"{}"

    async def go():
        for key in (d.token, "another"):
            asked = SimpleNamespace(headers={"host": "127.0.0.1", "x-desk-token": key}, body=body)
            yield (await d.quit_view(asked)).status_code

    async def both():
        return [status async for status in go()]

    assert run(both()) == [200, 403] and read[0] is False and len(read) == 2


def test_a_desk_that_fails_to_start_gives_its_turn_back(srv, job_apply_home, monkeypatch):
    from job_apply import desk_link

    d = desk_module.Desk(srv)
    monkeypatch.setattr(desk_module, "_desk", d)
    held = []

    async def start(**how):
        held.append(_start_file().exists())
        raise RuntimeError("no port")

    d.start = start
    with pytest.raises(RuntimeError, match="no port"):
        run(srv.open_job_desk())
    assert held == [True] and not _start_file().exists() and not desk_link.Turn._held


def test_a_second_start_finds_the_desk_on_whatever_port_it_got(running, desks_windows, capsys, monkeypatch):
    """With its usual port taken by another program the desk runs on another, and the shortcut started a second."""
    from job_apply import desk_open

    monkeypatch.setattr(desk_module, "get_desk", lambda srv: pytest.fail("a second desk was started"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        usual = s.getsockname()[1]
        assert desk_open.main(["--port", str(usual)]) == 0
    assert "already running. Its window was opened." in capsys.readouterr().out and len(desks_windows()) == 1


def test_a_desk_open_for_another_folder_is_said_by_its_name_alone(srv, running, job_apply_home, tmp_path, monkeypatch):
    """The owner's report of Jan 1: the desk that was open was another person's folder's, and Claude's tools, which read
    the default one, said "not open". desk_jobs and report_problem say which folder it is for, by its name, and how the
    person points Claude at it, and read nothing of it."""
    there = srv.add_job(url="https://careers.example.com/job/1", title="Hidden Title", company="Hidden Fab")["job"]
    assert run(srv.desk_jobs()).get("open") is True  # (the same folder's desk: linked, as before)
    assert "other_folder" not in run(srv.report_problem(job_id=there["id"]))
    [listed] = (tmp_path / "desks").glob("*.json")
    assert str(tmp_path) not in listed.read_text(encoding="utf-8") and "token" not in listed.read_text(encoding="utf-8")
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "profile.yaml").write_text((job_apply_home / "profile.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("JOB_APPLY_HOME", str(mine))
    monkeypatch.setattr(srv, "_tracker", None, raising=False)
    said = run(srv.desk_jobs())
    assert said["open"] is False and said["open_for_other_folders"] == ["job-apply"], said
    assert "\u201cjob-apply\u201d" in said["why"] and "JOB_APPLY_HOME" in said["why"], said
    with pytest.raises((ValueError, KeyError), match="JOB_APPLY_HOME"):
        run(srv.report_problem(job_id=there["id"] + 50))
    own = srv.add_job(url="https://careers.example.com/job/2", title="Technician", company="Example Fab")["job"]
    out = run(srv.report_problem(job_id=own["id"]))
    assert "another folder" in out["other_folder"] and "another folder" not in out["preview"], out
    for answer in (json.dumps(said), json.dumps(out)):
        assert "Hidden" not in answer and str(job_apply_home) not in answer, answer


def test_a_folder_listed_by_a_desk_that_is_gone_is_not_said_to_be_open(srv, job_apply_home, tmp_path, monkeypatch):
    monkeypatch.setattr(desk_module, "_desk", None)
    desks = tmp_path / "desks"
    desks.mkdir()
    (desks / "9.json").write_text(json.dumps({"port": 9, "pid": os.getpid(), "folder": "x", "which": "y"}),
                                  encoding="utf-8")
    (desks / "10.json").write_text("[]", encoding="utf-8")
    from job_apply import desk_link

    desk_link.say_open(11)
    assert (desks / "11.json").exists()
    desk_link.say_closed(11)
    assert not (desks / "11.json").exists()
    assert run(srv.desk_jobs()) == {"open": False, "why": "The Job Desk isn't open: open it with open_job_desk()."}

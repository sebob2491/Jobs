"""The link from Claude to a Job Desk running in another process (desk_link): one desk whoever opened it, only the
named tools run there, and its key never reaches Claude."""

import asyncio
import json
import os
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
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=60) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _call(port, key, tool, args=None):
    return _raw(port, "/api/claude", key, json.dumps({"tool": tool, "args": args or {}}).encode("utf-8"))


def _watch_files():
    return sorted(config.home().glob("desk_watch_*.json"))


@pytest.fixture
def running(srv, job_apply_home, tmp_path, monkeypatch):
    """A Job Desk run on its own in a second process, as the Start menu's is: its port and key."""
    (job_apply_home / "secrets.yaml").write_text(
        f'workday_password: "{PASSWORD}"\nemail_password: "{EMAIL_PASSWORD}"\n'
        f'ntfy_topic: "{TOPIC}"\nanthropic_api_key: "{API_KEY}"\n', encoding="utf-8")
    monkeypatch.setattr(desk_module, "_desk", None)
    log = tmp_path / "desk.log"
    with log.open("w", encoding="utf-8") as out:
        desk = subprocess.Popen([sys.executable, "-c",
                                 "from job_apply import desk_open\n"
                                 "raise SystemExit(desk_open.main(['--no-browser', '--port', '0']))\n"],
                                stdout=out, stderr=subprocess.STDOUT, env={**os.environ})
    info = None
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
        yield info["port"], info["token"]
    finally:
        if info:
            try:
                _raw(info["port"], "/api/quit", info["token"], b"{}")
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


def test_open_job_desk_opens_the_running_desk_and_gives_claude_no_key(srv, running, windows_opened, caplog):
    port, key = running
    with caplog.at_level("DEBUG"):
        said = run(srv.open_job_desk())
    assert len(_watch_files()) == 1, "a second desk was started"
    assert said["already_open"] is True and said["opened_in_browser"] is True and "url" not in said
    assert len(windows_opened) == 1 and windows_opened[0].startswith(f"http://127.0.0.1:{port}/?c=")
    told = json.dumps(said) + caplog.text
    assert key not in told and "?t=" not in told and "?c=" not in told
    assert all(secret not in told for secret in SECRETS)
    # the watch is this process's own server folder and that desk's watch file
    command = said["emailed_codes"]["watch_command"]
    assert (config.PLUGIN_ROOT / "server").as_posix() in command and _watch_files()[0].as_posix() in command
    quiet = run(srv.open_job_desk(open_browser=False))
    assert quiet["already_open"] is True and quiet["opened_in_browser"] is False and len(windows_opened) == 1


def test_a_second_start_from_a_terminal_says_no_key(running, windows_opened, capsys):
    """job-apply-desk run again, as Claude's own terminal may: the desk's address, with its key, isn't printed."""
    from job_apply import desk_open

    port, key = running
    for more in ([], ["--no-browser"]):
        assert desk_open.main(["--port", str(port), *more]) == 0
    said = capsys.readouterr()
    assert said.out.count("The Job Desk is already running.") == 2
    assert key not in said.out + said.err and "?c=" not in said.out + said.err
    assert len(windows_opened) == 1


def test_with_no_code_to_be_had_nothing_is_opened(srv, running, windows_opened, monkeypatch):
    from job_apply import desk_open

    monkeypatch.setattr(desk_open, "window_address", lambda url: None)
    said = run(srv.open_job_desk())
    assert said["already_open"] is True and said["opened_in_browser"] is False and not windows_opened
    assert "Look for its window" in said["note"] and running[1] not in json.dumps(said)


def test_the_desk_tools_reach_the_running_desk_and_their_answers_hold_no_secret(srv, running):
    from job_apply import desk_link

    port, key = running
    calls = {"mail_requests": {}, "indeed_requests": {},
             "give_mail": {"job_id": 1, "messages": []}, "give_indeed": {"results": []}}
    assert set(calls) <= desk_link.LINKED and desk_link.LINKED - set(calls) == set()
    for name, args in calls.items():
        status, raw = _call(port, key, name, args)
        assert status in (200, 400), (name, status, raw)
        for secret in (*SECRETS, key):
            assert secret.encode() not in raw, (name, raw)
    # the MCP server's tools hand their calls to it, and answer as that desk did
    mail = run(srv.mail_requests())
    assert mail["requests"] == [] and "isn't open" not in str(mail["why"])
    assert _watch_files()[0].as_posix() in mail["watch_command"]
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
    status, raw = _call(port, key, "give_indeed", {"results": ["x" * (2 * 1024 * 1024)]})
    assert status == 413 and b"too much" in raw
    assert _call(port, key, "mail_requests")[0] == 200  # (and the desk goes on)
    # the page's Show still works on this desk, by its own route alone
    shown = _raw(port, "/api/password/show", key, json.dumps({"name": "workday_password"}).encode("utf-8"))
    assert shown[0] == 200 and json.loads(shown[1]) == {"value": PASSWORD}
    for name in ("password_show_view", "/api/password/show", "_show_password"):
        assert _call(port, key, name, {"name": "workday_password"})[0] == 404


def test_the_browser_tools_leave_the_running_desk_its_browser(srv, running):
    # (as Claude calls them: the wrappers the MCP server registers)
    tools = {fn.__name__: fn for _, fn in srv._TOOLS}
    for name, args in (("open_application", {"url": "http://127.0.0.1:9/"}), ("click", {"target": "Next"})):
        with pytest.raises(Exception, match="The Job Desk is open and has the browser"):
            run(tools[name](**args))
    assert not srv.browser.is_open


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
def _something_on_a_port(get=200, post=404, wait=0.0, location=""):
    """Something answering on this computer in a desk's place, and the paths it was asked for."""
    asked: list[str] = []

    class Answer(BaseHTTPRequestHandler):
        def _say(self, status):
            asked.append(self.path)
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(status)
            if location:
                self.send_header("location", location)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def do_GET(self):
            self._say(get)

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


def _watch_file_for(port):
    (config.home() / f"desk_watch_{port}.json").write_text(
        json.dumps({"port": port, "token": "a-desks-key", "pid": 1}), encoding="utf-8")


def test_an_older_desk_is_said_to_be_one_and_no_second_desk_starts(srv, job_apply_home, monkeypatch, windows_opened):
    monkeypatch.setattr(desk_module, "_desk", None)
    monkeypatch.setattr(desk_module, "get_desk", lambda srv: pytest.fail("a second desk was started"))
    with _something_on_a_port(post=404) as (port, _):
        _watch_file_for(port)
        with pytest.raises(Exception, match="is an older version. Press Update now"):
            run(srv.mail_requests())
        said = run(srv.open_job_desk())
    assert said["already_open"] is True and "Look for its window" in said["note"] and not windows_opened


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
    monkeypatch.setattr(desk_module, "_desk", None)
    with _something_on_a_port() as (elsewhere, reached):
        with _something_on_a_port(post=302, location=f"http://127.0.0.1:{elsewhere}/take") as (port, _):
            _watch_file_for(port)
            with pytest.raises(Exception, match="stopped answering"):
                run(srv.mail_requests())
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

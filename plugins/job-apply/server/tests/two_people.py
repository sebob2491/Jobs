"""Two people's Job Desks in real processes, for the tests: each over its own folder in one made-up home folder."""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

# The page's key is in no file, nor in anything the desk says: the desk's process writes it down for the test beside its
# folder, with each page it opens, where nothing really opens
TOLD = """
import os
from job_apply import config, desk, window
def note(what, words):
    with open(f"{config.home()}.{what}", "a", encoding="utf-8") as f:
        f.write(words + chr(10))
writes = desk.Desk._write_watch_file
def told(self):
    note("key", self.token)
    writes(self)
desk.Desk._write_watch_file = told
window.open_window = lambda url, mode: note("opened", url) or mode
"""


def raw(port, path, key, data=None, **headers):
    """The status and bytes of a call to the desk on `port`, as any program on this computer would make it."""
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                     data=None if data is None else json.dumps(data).encode("utf-8"),
                                     headers={"x-desk-token": key, "content-type": "application/json", **headers})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=90) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def person(top: Path, folder: str, first: str, last: str, **more) -> Path:
    """A person set up by hand in `top`, with a resume and passwords of their own."""
    there = top / folder
    there.mkdir(parents=True)
    (there / "resume.pdf").write_bytes(b"%PDF-1.4\n% " + first.encode() + b"'s resume\n")
    profile = {
        "personal": {"first_name": first, "last_name": last, "email": f"{first.lower()}@example.com",
                     "phone": "480-555-0100" if first == "Alex" else "480-555-0199",
                     "address": {"street": f"1 {first} St", "city": "Phoenix", "state": "AZ", "zip": "85001",
                                 "country": "United States"}},
        "documents": {"resume": str(there / "resume.pdf")},
        "work_authorization": {"authorized_to_work": True, "requires_sponsorship": False},
        "preferences": {"titles": [f"{first} Technician"], "locations": ["Phoenix, AZ"]},
        "settings": {"browser_channel": "chromium"}, **more}
    (there / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    (there / "answers.yaml").write_text(
        f'answers:\n  - match: "^What is your favourite tool"\n    answer: "{first}s-wrench"\n', encoding="utf-8")
    (there / "secrets.yaml").write_text(f'workday_password: "{first}s-Pass-4417!"\n', encoding="utf-8")
    (there / "desk.json").write_text('{"auto_search": false}', encoding="utf-8")
    return there


def environment(top: Path, folder: Path | None = None) -> dict[str, str]:
    """A process's environment over `folder` in the home folder `top` (None: nothing said, as a shortcut starts one)."""
    env = {k: v for k, v in os.environ.items() if k != "JOB_APPLY_HOME"}
    env |= {"HOME": str(top), "USERPROFILE": str(top), "JOB_APPLY_NO_UPDATE_CHECK": "1", "JOB_APPLY_HEADLESS": "1",
            "JOB_APPLY_NO_VAULT": "1",
            # (nothing outside this computer is asked: a proxy that isn't there)
            "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9", "NO_PROXY": "127.0.0.1,localhost"}
    env = {k: v for k, v in env.items() if k not in ("http_proxy", "https_proxy", "no_proxy", "ALL_PROXY", "all_proxy")}
    return env if folder is None else {**env, "JOB_APPLY_HOME": str(folder)}


class RunningDesk:
    """A desk over `folder` in a process of its own (`code` run in it first)."""

    def __init__(self, top: Path, folder: Path, code: str = "") -> None:
        self.folder = folder
        self.key_file = Path(f"{folder}.key")
        self.key_file.unlink(missing_ok=True)
        self.log = Path(f"{folder}.log")
        with self.log.open("w", encoding="utf-8") as out:
            self.process = subprocess.Popen(
                [sys.executable, "-c", f"{TOLD}{code}\nfrom job_apply import desk_open\n"
                                       "raise SystemExit(desk_open.main(['--no-browser', '--port', '0']))\n"],
                stdout=out, stderr=subprocess.STDOUT, env=environment(top, folder))
        self.port, self.link_key = 0, ""
        for _ in range(600):
            for file in folder.glob("desk_watch_*.json"):
                try:
                    said = json.loads(file.read_text(encoding="utf-8"))
                    if said["pid"] == self.process.pid and raw(said["port"], "/api/safety", said["token"])[0] == 200:
                        self.port, self.link_key = said["port"], said["token"]
                except (OSError, ValueError, KeyError):
                    pass
            if self.port:
                break
            assert self.process.poll() is None, self.log.read_text(encoding="utf-8")
            time.sleep(0.1)
        assert self.port, self.log.read_text(encoding="utf-8")
        self.key = self.key_file.read_text(encoding="utf-8").split()[-1]

    def opened(self) -> list[str]:
        """The pages its window was opened with."""
        file = Path(f"{self.folder}.opened")
        return file.read_text(encoding="utf-8").split() if file.exists() else []

    def get(self, path):
        status, body = raw(self.port, path, self.key)
        assert status == 200, (path, status, body[:300])
        return json.loads(body)

    def post(self, path, **body):
        status, said = raw(self.port, path, self.key, body)
        return status, json.loads(said)

    def runs(self) -> list[dict]:
        """The jobs on it, each as its card has it."""
        state = self.get("/api/state")
        return [r["run"] for r in [*state["others"], *state["listings"]] if r.get("run")]

    def stop(self) -> None:
        if self.process.poll() is None:
            try:
                raw(self.port, "/api/quit", self.key, {})
                self.process.wait(30)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait(30)

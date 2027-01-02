import asyncio
import contextlib
import copy
import inspect
import json
import io
import os
import sqlite3
import subprocess
import sys
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import keyring.core
import keyring.errors
import pytest
import yaml
from playwright.async_api import Browser, async_playwright

from job_apply import config

FIXTURES = Path(__file__).parent / "fixtures"
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


# ---------------------------------------------------------------- yaml.safe_load and config.read_yaml, once a text
# The desk reads the shipped employer lists again on calls that need them (search.every_employer,
# pipeline._employer_mail_domains, datapack's installed reference): the datapack tests' mail-sender checks made 3,900
# such readings, 240 of their 250 s with PyYAML's Python reader (Dec 14). In tests a text is parsed once: a reading of
# the same text (or bytes) again is a deep copy of the first one's result, which is what parsing it again returns (both
# are pure functions of the text), so a caller that changes what it got never changes another's. Text that fails to
# parse fails every time, as before (nothing is kept for it), and a stream is read and parsed under its own name. Only
# these two: the data pack's own strict loader (datapack._Strict, through yaml.load) parses every pack file each time,
# as it does for a person. A test that counts what the desk parses asks for `real_yaml`.
_safe_load = yaml.safe_load
_read_yaml = config.read_yaml
_parsed: dict[tuple[Any, ...], Any] = {}


def _once(real: Callable[[Any], Any]) -> Callable[[Any], Any]:
    def load(stream: Any) -> Any:
        if isinstance(stream, (str, bytes)):
            text, again = stream, stream
        elif hasattr(stream, "read"):
            text = stream.read()
            again = io.StringIO(text) if isinstance(text, str) else io.BytesIO(text)
            again.name = getattr(stream, "name", "<file>")  # (as yaml's marks name a stream)
        else:
            return real(stream)
        key = (real, type(text), text)
        if key not in _parsed:
            if len(_parsed) > 512:
                _parsed.clear()
            _parsed[key] = real(again)
        return copy.deepcopy(_parsed[key])

    return load


yaml.safe_load = _once(_safe_load)
config.read_yaml = _once(_read_yaml)


@pytest.fixture
def real_yaml(monkeypatch):
    """The readers as they are for a person: every reading parses."""
    monkeypatch.setattr(yaml, "safe_load", _safe_load)
    monkeypatch.setattr(config, "read_yaml", _read_yaml)


PROFILE = {
    "personal": {
        "first_name": "Sam",
        "last_name": "Rivera",
        "email": "sam.rivera@example.com",
        "phone": "480-555-0123",
        "phone_country_code": "+1",
        "address": {"line1": "100 W Main St", "city": "Chandler", "state": "AZ", "postal_code": "85225",
                    "country": "United States"},
        "linkedin_url": "https://www.linkedin.com/in/samrivera",
    },
    "documents": {"resume": "RESUME_PLACEHOLDER"},
    "work_authorization": {"authorized_to_work": True, "requires_sponsorship": False, "us_person": True,
                           "over_18": True},
    # (the profile names every employer, and none through an agency: so "Have you worked for <another employer>?" is No)
    "history": {"previous_employers": ["Intel"], "all_employers_listed": True, "agency_or_contract_work": False},
    "preferences": {"willing_to_travel": "Yes, up to 75%", "how_did_you_hear": "LinkedIn",
                    "willing_to_relocate": False},
    "eeo": {"gender": "Decline to self-identify", "veteran": "I don't wish to answer"},
    "answers": [{"match": "clean ?room", "answer": "Yes"}, {"match": "lift", "answer": None}],
    "work_history": [
        {"title": "Equipment Technician", "company": "Intel", "location": "Chandler, AZ", "start": "2021-03",
         "end": "present", "description": "Maintained 300mm etch and deposition tools."},
        {"title": "Maintenance Technician", "company": "Example Fab Services", "location": "Tempe, AZ",
         "start": "Jun 2018", "end": "02/2021", "description": "PMs and troubleshooting on vacuum pumps."},
    ],
    "education_history": [
        {"school": "Arizona State University", "degree": "BS Electrical Engineering", "major": "Electrical Engineering",
         "gpa": 3.4, "start": 2016, "end": 2020},
    ],
    # (account handling off: the tests of the desk leaving Create Account to the person; the
    # manage_accounts tests turn it on. One job at a time: the desk as it was before jobs_at_once, whose tests
    # take jobs in order; the tests of jobs at once set their own)
    "settings": {"submit_mode": "review", "browser_channel": "chromium", "headless": True, "manage_accounts": False,
                 "jobs_at_once": 1},
}


_connect = sqlite3.connect


def _quick_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    conn = _connect(*args, **kwargs)
    if not kwargs.get("uri"):  # (never the doctor's read-only look)
        # (at a file another connection holds, or a damaged one, this fails at once and is left: whoever opened it meets
        # that where it reads, as a person's desk does)
        waits = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.execute("PRAGMA busy_timeout = 0")
        with contextlib.suppress(sqlite3.Error):
            conn.execute("PRAGMA synchronous = OFF")
        conn.execute(f"PRAGMA busy_timeout = {waits}")
    return conn


@pytest.fixture(autouse=True)
def job_apply_home(tmp_path, monkeypatch):
    home = tmp_path / "job-apply"
    home.mkdir()
    resume = home / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4\n% test resume\n")
    profile = {**PROFILE, "documents": {"resume": str(resume)}}
    (home / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    monkeypatch.setenv("JOB_APPLY_HOME", str(home))
    monkeypatch.setenv("JOB_APPLY_HEADLESS", "1")
    # a page read with no form is read again a moment later (Oracle's draw theirs late): in tests, 20 ms apart,
    # not 500 (about a minute of the suite); test_inspect_waits_for_a_form_drawn_late keeps the real wait
    from job_apply import browser
    monkeypatch.setattr(browser, "FORM_DRAW_WAIT", 20)
    monkeypatch.setenv("JOB_APPLY_NO_UPDATE_CHECK", "1")  # no look at GitHub for a newer version
    # a developer's own phone alerts topic never gets a test's alerts (phone.py; its post refuses too, in a test without
    # a transport of its own)
    monkeypatch.delenv("JOB_APPLY_SECRET_NTFY_TOPIC", raising=False)
    # (a test's tracker is thrown away: nothing is gained by each write waiting on the disk, and CI's Windows machines
    # took 150 ms a write, and over 30 seconds with eight workers at it)
    monkeypatch.setattr(sqlite3, "connect", _quick_connect)
    from job_apply import places
    places.forget()  # (which places file is in use is looked at afresh: this test's home, not the last one's)
    return home


class MemoryVault(keyring.backend.KeyringBackend):
    """A password vault in memory, for the tests: no test ever reaches the computer's own (Windows Credential
    Manager, the macOS Keychain, a Secret Service)."""

    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.store.pop((service, username), None) is None:
            raise keyring.errors.PasswordDeleteError(username)


@pytest.fixture(autouse=True)
def no_sites_paced():
    """No site is paced when a test starts, and none stays paced after it (search._SITES is the process's)."""
    from job_apply import search

    search._SITES.clear()
    search._WAITING.clear()
    for kept in (search._RESTS, search._STRIKES, search._LIMITED, search._CENTRE_LAST, search._CENTRE_TURNS):
        kept.clear()
    yield
    search._SITES.clear()
    search._WAITING.clear()
    for kept in (search._RESTS, search._STRIKES, search._LIMITED, search._CENTRE_LAST, search._CENTRE_TURNS):
        kept.clear()


@pytest.fixture(autouse=True)
def memory_vault(monkeypatch):
    """Every test's password vault is one in memory (vault.py finds it out afresh); a program a test starts gets
    keyring's null one, which keeps nothing, so it falls back to secrets.yaml."""
    from job_apply import vault

    fake = MemoryVault()
    monkeypatch.setattr(keyring.core, "_keyring_backend", fake)
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.delenv(vault.OFF_SWITCH, raising=False)
    vault.reset()
    yield fake
    vault.reset()


@pytest.fixture
def no_vault(monkeypatch, memory_vault):
    """A computer without a password vault (a headless Linux, CI): keyring's "fail" backend."""
    from keyring.backends import fail

    from job_apply import vault

    monkeypatch.setattr(keyring.core, "_keyring_backend", fail.Keyring())
    vault.reset()


def fixture_url(name: str) -> str:
    return (FIXTURES / name).resolve().as_uri()


async def stored(r: Any) -> dict[str, str]:
    """What a job's page put in localStorage (a mock site's word of what was sent, say), read in the job's own tab, the
    one that wrote it: never in another. Each page saved on this computer (a file: address) has a process of its own,
    and under load Chromium now and then never tells the others what one of them stored: a tab open since before shows
    the storage as it was, for good, and as often as not so do a new tab and the same tab loaded again (measured Dec 26
    with two plain tabs and no desk: 29 of 360 rounds, never one of 360 over http). "Nothing was sent" was then said of
    applications that had thanked for themselves. A test whose site must still know it in a later tab: site_keeps."""
    return dict(await r.page.evaluate("({...localStorage})"))


async def site_keeps(srv: Any, kept: dict[str, str]) -> None:
    """The site still knows `kept` (its localStorage) in every page of it opened from now on, as a site's server would:
    a file: page can't be left to find what another tab's stored (see stored). For a mock site whose application is one
    page: it's put back each time one opens."""
    await srv.browser._ctx.add_init_script(
        "if (location.protocol === 'file:' && window.top === window) "
        f"for (const [k, v] of Object.entries({json.dumps(kept)})) localStorage.setItem(k, v);")


def launch_options() -> dict:
    """For tests that start a browser of their own: the same Chromium the app is told to use."""
    exe = os.environ.get("JOB_APPLY_CHROMIUM_PATH")
    return {"executable_path": exe} if exe else {}


def playwright_browsers() -> Path:
    """Where `playwright install` puts its browsers: its own default on each system (on Windows,
    AppData\\Local; looking only in ~/.cache skipped every browser test there)."""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"


# JOB_APPLY_NO_BROWSER=1: the tests that need no browser alone (CI's Python 3.10 run: the language's differences are
# the Python code's, which these tests cover; a browser's behaviour is the same under either Python, and 3.13 runs every
# browser test, as Windows does). The browser tests are skipped (browser_available) or left out (pytest_collection_
# modifyitems: a test that uses the server's browser, `srv` or the event loop it runs on).
NO_BROWSER = os.environ.get("JOB_APPLY_NO_BROWSER") == "1"
BROWSER_FIXTURES = {"srv", "loop", "worker_loop"}


def browser_available() -> bool:
    if NO_BROWSER:
        return False
    if os.environ.get("JOB_APPLY_CHROMIUM_PATH"):
        return True
    return any(playwright_browsers().glob("chromium-*"))


# The desk's waits for pages that draw late (their production values in pipeline.py and browser.py), shortened for the
# tests: a mock site here draws at once or within a few seconds (the longest, 5 s, is workday-account.html's &slow
# refusal: its tests set the sign-in's settle to 7 s), and a test that sits out the production 10 to 30 seconds for a
# button that never comes spends them for nothing (the whole-program review of Oct 15: 87 wait-heavy tests, 562 s of
# worker time). A test that sets a wait itself keeps its own value (its setattr comes after this one), and one timed
# against the real waits on purpose opts out with @pytest.mark.real_waits.
# (Dec 14, the second pass: the looks of the desk's waits (WAIT_STEP) four times as often, a page settled on its load
# event and 120 ms with nothing drawn (SETTLE_STATE, SETTLE_QUIET: the network-idle wait alone is 500 ms a settle, and
# a mock site's pages come from files), a submit's first look and its later looks sooner, and the waits for a tab or
# an application that never comes on a mock site shorter: test_pipeline's tests took half the time. A test whose page
# draws later than these sets its own, as test_follows_an_application_that_opens_in_a_new_tab_late does.)
FAST_WAITS = {
    "pipeline": {"LATE_BUTTONS_WAIT": 5, "SIGN_IN_SETTLE": 3, "RESET_SETTLE": 3, "STEP_SAVE_WAIT": 3,
                 "STEP_LOAD_WAIT": 8, "BLANK_PAGE_WAIT": 8, "SIGN_IN_STEP_WAIT": 8, "ACCOUNT_WAIT": 7,
                 "ACCOUNT_STEP_WAIT": 5, "NOTICE_WAIT": 3, "NEW_TAB_WAIT": 0.75, "ACCOUNT_DRAW_WAIT": 0.5,
                 "ACCOUNT_QUIET_WAIT": 0.25,
                 "WAIT_STEP": 0.25, "DESK_SETTLE": 5, "LOADING_WAIT": 3,
                 # (the Applier's poll and its settles: a mock site answers at once)
                 "POLL_SECONDS": 0.3, "ONCE_SETTLE": 0.2, "REFUSAL_SETTLE": 0.5, "INDICATOR_GONE_SETTLE": 0.5,
                 "LEFT_SIGN_IN_SETTLE": 0.5},
    # (how often a running search's openings are merged into the desk's list)
    "desk": {"SHOW_SECONDS": 0.05},
    # (the Workday data centre's pause and rest between requests: a mock site never asks for them)
    "search": {"WORKDAY_PAUSE": 0.01, "WORKDAY_REST": 0.1},
    "browser": {"SETTLE_WAIT": 4, "CONFIRM_WAIT": 5, "UPLOAD_SHOWN_WAIT": 6, "UPLOAD_RELOAD_START": 0.3,
                "FRAME_WAIT": 4, "LOST_FILL_WAIT": 0.15, "SAVED_DRAW_WAIT": 500,
                "BLOCK_DRAW_WAIT": 1500, "CARD_EDIT_WAIT": 2000, "SETTLE_STATE": "load", "SETTLE_QUIET": 120,
                "SUBMIT_SETTLE": 300,
                "CONFIRM_LOOK": 0.25,
                # (the menu reader's, in ms: a mock's list shows its choices at once, or the test sets its own wait)
                "LIST_OPEN_WAIT": 600, "COMBO_OPEN_WAIT": 300, "LIST_PLACEHOLDER_WAIT": 1200, "PICK_OPEN_WAIT": 600,
                "LIST_REOPEN_WAIT": 900, "LIST_JUMP_WAIT": 500, "LIST_FILTER_WAIT": 800, "LIST_SEARCH_WAIT": 900,
                "LIST_NEW_WAIT": 500},
}


def pytest_configure(config):
    config.addinivalue_line("markers", "real_waits: keep the desk's production waits (a test timed against them)")
    config.addinivalue_line("markers", "own_browser: the desk starts a browser of its own for this test, as the app "
                                       "does, instead of a context in the worker's (see one_browser_per_worker)")
    config.addinivalue_line("markers", "slow: takes 20 s or more on CI (its --durations list): CI starts these first "
                                       "(JOB_APPLY_SLOW_FIRST), and -m \"not slow\" leaves them out of a quicker run")


@pytest.fixture(autouse=True)
def fast_waits(request, monkeypatch):
    if request.node.get_closest_marker("real_waits"):
        return
    from job_apply import browser, desk, pipeline, search
    for name, value in FAST_WAITS["desk"].items():
        monkeypatch.setattr(desk, name, value)
    for name, value in FAST_WAITS["search"].items():
        monkeypatch.setattr(search, name, value)
    for name, value in FAST_WAITS["pipeline"].items():
        monkeypatch.setattr(pipeline, name, value)
    for name, value in FAST_WAITS["browser"].items():
        monkeypatch.setattr(browser, name, value)


@pytest.fixture(autouse=True)
def time_to_read(monkeypatch):
    """A resume's reading gets as long as a crowded machine needs (one of GitHub's Windows ones took over the desk's
    5 seconds): how long the desk gives it is test_a_reading_that_takes_too_long_is_given_up's to check."""
    from job_apply import resume_local
    monkeypatch.setattr(resume_local, "SECONDS_MOST", 60.0)


# ---------------------------------------------------------------- one browser per worker
# Each test used to start a Playwright and a Chromium of its own: about 1.2 s a test, for some 500 tests (the code
# review of Oct 16). Now each xdist worker (or a run without xdist) starts them once, on an event loop its tests share
# (`loop`), and each test gets a fresh context in that browser: cookies, storage, cache, downloads, viewport and routes
# of its own, as a browser started for it had. What a test leaves running on the loop is cancelled after it, and what
# it leaves open in the browser is closed. A test that needs a browser process of its own (one that crashes a tab,
# which now and then takes the whole browser down with it) says so with @pytest.mark.own_browser: the desk then starts
# one for it, as the app does.


class _Worker:
    """This worker's event loop, Playwright and browser."""
    loop: asyncio.AbstractEventLoop | None = None
    playwright: Any = None
    browser: Any = None
    launched: dict = {}  # the options it was launched with


WORKER = _Worker()


def worker_launch() -> dict:
    """What the worker's browser is launched with: the tests' Chromium, headless, with the desk's own switches (its
    tabs behind the one in front never throttled: BACKGROUND_TABS_RUN)."""
    from job_apply.browser import BACKGROUND_TABS_RUN

    return {"headless": True, "args": list(BACKGROUND_TABS_RUN), **launch_options()}


async def worker_playwright():
    if WORKER.playwright is None:
        WORKER.playwright = await async_playwright().start()
    return WORKER.playwright


async def worker_browser():
    """The worker's browser: started the first time a test asks for it (and again if it went down, or a test has
    another Chromium named for the tests)."""
    if WORKER.browser is None or not WORKER.browser.is_connected() or WORKER.launched != worker_launch():
        if WORKER.browser is not None:
            with contextlib.suppress(Exception):
                await WORKER.browser.close()
        WORKER.launched = worker_launch()
        WORKER.browser = await (await worker_playwright()).chromium.launch(**WORKER.launched)
    return WORKER.browser


def _stop_leftovers(lp: asyncio.AbstractEventLoop) -> None:
    """Cancel what a test left running on the loop, so that none of it runs on into the next test (a loop of each
    test's own, closed after it, stopped it there). A Playwright's connection is left to its stop: the worker's runs on
    for the next test, and the one of a browser of the test's own is stopped as that browser closes (cancelled, the
    close would wait forever for the browser's answer)."""
    left = [t for t in asyncio.all_tasks(lp) if getattr(t.get_coro(), "__qualname__", "") != "Connection.run"]
    for task in left:
        task.cancel()
    if left:
        lp.run_until_complete(asyncio.wait(left, timeout=30))
    stuck = [t for t in left if not t.done()]
    assert not stuck, f"what the test left running wouldn't stop: {stuck}"


@pytest.fixture(scope="session")
def worker_loop():
    lp = WORKER.loop = asyncio.new_event_loop()
    yield lp
    for end in (WORKER.browser and WORKER.browser.close, WORKER.playwright and WORKER.playwright.stop):
        if end:
            with contextlib.suppress(Exception):
                lp.run_until_complete(end())
    WORKER.loop = WORKER.playwright = WORKER.browser = None
    lp.close()


@pytest.fixture
def loop(worker_loop):
    """The worker's event loop (the worker's browser runs on it), for this test."""
    asyncio.set_event_loop(worker_loop)
    yield worker_loop
    _stop_leftovers(worker_loop)
    asyncio.set_event_loop(None)  # (a test that runs a coroutine without asking for a loop fails, as it did)


# (Browser.new_context's options: launch_persistent_context's others are the browser's own)
_CONTEXT_OPTIONS = set(inspect.signature(Browser.new_context).parameters) - {"self"}

# A mock site's page saved on this computer (a file: address) keeps what happened in its tab's sessionStorage, as a real
# site keeps it on its server. CI's headless browser (Chrome 153's headless shell), under load, now and then hands such
# a page a sessionStorage without what the page before it in its tab stored, and a later page the older one again (the
# sooner the page reads it as it starts, the more often; never over http; the tab's name is never lost: measured Nov 9,
# test_pipeline's test_two_mock_pages_remember_what_a_lost_sessionStorage_forgot). So in the tests' browser each such
# page's sessionStorage is kept in its tab's name too (its ss= part, beside any part a page keeps there itself), as the
# page stores, and put back from it the first time the page uses it: never sooner, which would bring on what it mends.
# Only a file: page in a tab of its own: never a frame, a page over http or https (the desk's own, a routed site's), nor
# localStorage (the browser's, not one tab's). The desk's own code has none of this.
KEEPS_SESSION_STORAGE = r"""
(() => {
  if (location.protocol !== 'file:' || window.top !== window) return;
  const real = {};
  for (const how of ['getItem', 'setItem', 'removeItem', 'clear', 'key']) real[how] = Storage.prototype[how];
  const parts = () => (window.name || '').split(';').filter(Boolean);
  let ready = false;
  const restore = (store) => {
    if (ready) return;
    ready = true;
    const part = parts().find((p) => p.startsWith('ss='));
    let kept = null;
    try { kept = part ? JSON.parse(decodeURIComponent(part.slice(3))) : null; } catch (e) { /* not this script's */ }
    if (!kept || typeof kept !== 'object') return;
    for (const key of Object.keys(store)) {
      if (!Object.prototype.hasOwnProperty.call(kept, key)) real.removeItem.call(store, key);
    }
    for (const [key, value] of Object.entries(kept)) {
      if (real.getItem.call(store, key) !== value) real.setItem.call(store, key, value);
    }
  };
  const keep = (store) => {
    const all = {};
    for (const key of Object.keys(store)) all[key] = real.getItem.call(store, key);
    window.name = [...parts().filter((p) => !p.startsWith('ss=')),
                   'ss=' + encodeURIComponent(JSON.stringify(all))].join(';');
  };
  for (const how of Object.keys(real)) {
    Storage.prototype[how] = function (...args) {
      let mine = false;
      try { mine = this === window.sessionStorage; } catch (e) { /* no storage for this page */ }
      if (mine) restore(this);
      const out = real[how].apply(this, args);
      if (mine && how !== 'getItem' && how !== 'key') keep(this);
      return out;
    };
  }
})();
"""


class _WorkerPlaywright:
    """`async_playwright()` as the desk's BrowserSession gets it in a test: each launch it asks for is a fresh context
    in the worker's browser, and its stop leaves the worker's Playwright running. A launch the worker's browser can't
    stand in for (another browser or channel, a window shown, launch options of its own) is the real
    launch_persistent_context, in a browser of its own; on a loop other than the worker's (a test's asyncio.run), the
    session gets a Playwright of its own, as before."""

    def __init__(self, opened: list) -> None:
        self.opened = opened
        self.chromium = self

    async def start(self):
        if asyncio.get_running_loop() is not WORKER.loop:
            return await async_playwright().start()
        return self

    async def stop(self) -> None:
        pass  # (the worker's: kept for its next test)

    async def launch_persistent_context(self, **options):
        launch = {k: v for k, v in options.items() if k not in _CONTEXT_OPTIONS and k != "user_data_dir"}
        if launch == worker_launch():
            browser = await worker_browser()
            ctx = await browser.new_context(**{k: v for k, v in options.items() if k in _CONTEXT_OPTIONS})
        else:
            ctx = await (await worker_playwright()).chromium.launch_persistent_context(**options)
        await ctx.add_init_script(KEEPS_SESSION_STORAGE)  # (the mock sites' pages: their tab's storage, kept)
        self.opened.append(ctx)
        return ctx


@pytest.fixture(autouse=True)
def one_browser_per_worker(request, monkeypatch):
    if request.node.get_closest_marker("own_browser"):
        yield
        return
    from job_apply import browser
    opened: list = []
    monkeypatch.setattr(browser, "async_playwright", lambda: _WorkerPlaywright(opened))
    yield
    for ctx in opened:  # (any the test left open: srv closes the desk's)
        with contextlib.suppress(Exception):
            WORKER.loop.run_until_complete(ctx.close())


class _PersonsBrowser:
    """The person's own browser, beside the desk's, in the worker's browser: as Browser.new_page has it, each page in
    a fresh context of its own."""

    def __init__(self, browser) -> None:
        self._browser = browser
        self._contexts: list = []

    async def new_page(self, **options):
        ctx = await self._browser.new_context(**options)
        self._contexts.append(ctx)
        return await ctx.new_page()

    async def close(self) -> None:
        while self._contexts:
            await self._contexts.pop().close()


@contextlib.asynccontextmanager
async def person_browser():
    """A browser of the person's own, for a test of the desk's page: fresh, and closed afterwards."""
    if asyncio.get_running_loop() is not WORKER.loop:
        async with async_playwright() as pw:
            yield await pw.chromium.launch(**launch_options())
        return
    person = _PersonsBrowser(await worker_browser())
    try:
        yield person
    finally:
        with contextlib.suppress(Exception):
            await person.close()


async def open_desk(page, desk, at: str = "home") -> None:
    """The desk's page opened on one of its side menu's pages (home, openings, applications, answers, working,
    settings or help), its state drawn. A card shows only on its own page, so a test opens the page its card is on;
    one that uses two pages presses the menu's link for the second, as a person would. A panel of the Settings page
    (the design's D1) is opened by its address, as `at="settings/applying"`: that panel shown."""
    await page.goto(f"{desk.url}#{at}")
    # (in the page, not in sight: under 1,024 px wide the side menu shows its icons only, the version out of sight)
    await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
    if "/" in at:
        await page.wait_for_function("([at, panel]) => document.body.dataset.page === at"
                                     " && document.body.dataset.panel === panel", arg=at.split("/", 1))


async def open_filter(page, name: str) -> None:
    """One of the Openings page's drop-downs (the design's Version B, B3) opened, as a person would, by pressing its
    summary (left as it is when it's open already): a filter by its data-f (sort, pay, posted, within, workplace or
    more, More filters), or "add" for Add job links. A choice in Sort, Posted or Within closes its drop-down, so a test
    that presses two opens it again first."""
    where = "#add-drop" if name == "add" else f"#filters details[data-f={name}]"
    if not await page.eval_on_selector(where, "(d) => d.open"):
        await page.click(f"{where} > summary")


async def press_more(page, job, act: str) -> None:
    """A job card's More menu opened (as a person would, by its button), and its item `act` pressed. The card must be
    open: one that is closed is opened first, by its chevron."""
    await page.wait_for_selector(f'[data-body="{job}"]', state="attached")
    await page.wait_for_timeout(100)  # (the card's open or closed is set once it is drawn)
    if await page.locator(f'[data-body="{job}"]').is_hidden():
        await page.click(f'[data-open="{job}"]')
    if await page.locator(f"#more-{job}").is_hidden():
        await page.click(f"#more-btn-{job}")
    await page.click(f"#more-{job} [data-job-act={act}]")


async def press_menu(page, at: str) -> None:
    """The side menu's link for the page `at` pressed, as a person would, and that page shown. For a panel of the
    Settings page (`at="settings/applying"`), the side menu's Settings (unless Settings shows already), then the
    panel's link in Settings' own menu."""
    name, _, panel = at.partition("/")
    if not panel or await page.evaluate("() => document.body.dataset.page") != name:
        await page.click(f".nav a[href='#{name}']")
        await page.wait_for_function("(at) => document.body.dataset.page === at", arg=name)
    if panel:
        await page.click(f".snav a[href='#{at}']")
        await page.wait_for_function("(panel) => document.body.dataset.panel === panel", arg=panel)


@pytest.fixture
def srv(job_apply_home, loop):
    """The MCP server module with a fresh tracker; closes its browser afterwards."""
    from job_apply import server

    server._tracker = None
    server.browser.current_job_id = None
    yield server
    try:
        _stop_leftovers(loop)  # (before the browser and the tracker close under it)
    finally:
        loop.run_until_complete(server.browser.close())
        if server._tracker:
            server._tracker.close()
            server._tracker = None


@pytest.fixture
def smoke_script(tmp_path):
    """scripts/live_smoke.py in a process of its own, short of a browser: `smoke_script(env, *args)` runs it with
    `args`, its --out in tmp_path, and of the test identity's values only those in `env` (its home goes in tmp_path).
    Gives its exit code and all it printed."""
    def smoke(env: dict, *args: str) -> tuple[int, str]:
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(("LIVE_TEST_", "JOB_APPLY_SECRET_", "JOB_APPLY_LIVE_TEST_"))}
        out = subprocess.run([sys.executable, str(SCRIPTS / "live_smoke.py"), *args, "--out", str(tmp_path / "out")],
                             env={**clean, **env, "TMPDIR": str(tmp_path)}, capture_output=True, text=True,
                             timeout=120)
        return out.returncode, out.stdout + out.stderr

    return smoke


@pytest.fixture
def fake_open(monkeypatch) -> list[int]:
    """The Applier's _open with no page: each job (by id) as it would open, noted in the list this gives, and its pass
    ends at once, ready on its review page."""
    from job_apply import pipeline

    opened: list[int] = []

    async def open_(self, r):  # (where the application's page would open)
        opened.append(r.job_id)
        r.status, r.reason = "ready", "Filled and waiting on the review page."
        return False

    monkeypatch.setattr(pipeline.Applier, "_open", open_)
    return opened


@pytest.fixture
def fake_launch(monkeypatch):
    """Playwright as the desk's BrowserSession starts it, with a Chromium that won't start: `fake_launch(error)` puts
    it in place, and each launch_persistent_context's options go in the list it gives before it raises a PlaywrightError
    saying `error`."""
    from job_apply import browser as browser_module

    def launch(error: str) -> list[dict]:
        launched: list[dict] = []

        class Chromium:
            async def launch_persistent_context(self, **kw):
                launched.append(kw)
                raise browser_module.PlaywrightError(error)

        class Playwright:
            chromium = Chromium()

            async def stop(self):
                pass

        class Starter:
            async def start(self):
                return Playwright()

        monkeypatch.setattr(browser_module, "async_playwright", lambda: Starter())
        return launched

    return launch


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


def by_label(fields, text):
    return next(f for f in fields if text.lower() in f["label"].lower())


async def check_fixture_extraction(server, html: Path, expect: dict) -> list[str]:
    """Open a saved page and report expected fields that are no longer extracted."""
    await server.browser.goto(html.resolve().as_uri())
    data = await server.browser.inspect(include_dropdown_options=False)
    got = data["fields"]
    problems = []
    texts = {str(a.get("text") or "").strip() for a in data.get("actions") or []}
    problems += [f"missing button {t!r}" for t in expect.get("actions") or [] if t not in texts]
    for want in expect["fields"]:
        same = [f for f in got if f.get("label") == want["label"] and f.get("kind") == want["kind"]]
        if not same:
            problems.append(f"missing {want['kind']} field {want['label']!r}")
        elif "required" in want and not any(bool(f.get("required")) == want["required"] for f in same):
            problems.append(f"required flag changed for {want['label']!r}")
    return problems


def slow_first(items: list) -> list:
    """The same tests, those marked slow first (each group in the order it had)."""
    slow = [item for item in items if item.get_closest_marker("slow")]
    return slow + [item for item in items if not item.get_closest_marker("slow")]


def pytest_collection_modifyitems(config, items):
    """JOB_APPLY_TEST_SHARD=1/6 runs only that part of the suite (CI runs the parts on separate
    machines). A test's part comes from its id, so every machine and xdist worker agrees.

    JOB_APPLY_SLOW_FIRST=1 then puts the part's slow tests first (after the split, so each test stays in its part),
    so that none is handed out last to make the part's tail. CI runs it with xdist's --maxschedchunk=1, and needs it:
    by default xdist starts each worker on a block of the tests in their order (a quarter of its share, about 28 on
    CI), so the first worker would get every slow test and run them one after another. One at a time, each worker
    starts with two tests and gets the next one in line whenever it finishes one."""
    if NO_BROWSER:
        browser = [item for item in items if BROWSER_FIXTURES & set(getattr(item, "fixturenames", ()))]
        config.hook.pytest_deselected(items=browser)
        items[:] = [item for item in items if item not in browser]
    shard = os.environ.get("JOB_APPLY_TEST_SHARD")
    if shard:
        part, parts = (int(x) for x in shard.split("/"))
        mine = [zlib.crc32(item.nodeid.encode()) % parts == part - 1 for item in items]
        config.hook.pytest_deselected(items=[item for item, keep in zip(items, mine) if not keep])
        items[:] = [item for item, keep in zip(items, mine) if keep]
    if os.environ.get("JOB_APPLY_SLOW_FIRST") == "1":
        items[:] = slow_first(items)


def pytest_make_parametrize_id(config, val, argname):
    """A short name for a long case: pytest keeps the running test's name in an environment variable, and Windows allows
    those 32,767 characters."""
    return f"{argname}-{len(val)}-long" if isinstance(val, (str, bytes)) and len(val) > 500 else None

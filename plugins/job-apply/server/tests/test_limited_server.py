"""A server that answers "too many requests" (a real desk's Workday): the other queued jobs on it are held, one tries
when the hold ends, and a page that loads normally releases them."""
import functools
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import browser_available, open_desk, person_browser, run
from job_apply import pipeline
from job_apply.limited import server_of
from job_apply.pipeline import Applier
from test_desk import _stopped_desk
from test_pipeline import until
from test_site_refusing import _Refusing

FAB = "https://alphafab.wd5.myworkdayjobs.com/en-US/Careers/job/1"
MARKET = "https://examplemarket.wd5.myworkdayjobs.com/External/job/2"
OTHER = "https://examplemarket.wd1.myworkdayjobs.com/External/job/3"
PLAIN = "https://careers.example.com/job/4"


class _Tab:
    def __init__(self, url, status):
        self.url, self._ja_status, self._ja_status_at = url, status, time.monotonic()

    def is_closed(self):
        return False


def _job(srv, url, company="Alpha Fab"):
    return srv.add_job(url=url, title="Technician", company=company)["job"]["id"]


def _pass_ends(applier, job_id, url, status=200, began=None):
    """A pass of this job's that has just ended on a page that came with `status`."""
    r = applier.runs[job_id]
    r.pass_mono, r.pass_at = time.monotonic(), time.time() if began is None else began
    r.page, r.url = _Tab(url, status), url
    if status == 429:
        r.status, r.need, r.code = "needs_you", "stuck", "try_later"
        r.reason = "The site says \u201cSomething went wrong.\u201d" + pipeline._LEAVE_IT
    else:
        r.status, r.need, r.code, r.reason = "ready", "", "", ""
    applier.tasks = type(applier.tasks)(t for t in applier.tasks if t[1] != job_id)
    applier._retry_later(r, "apply")
    applier._note_limit(r, "apply")
    return r


def _queued(srv, applier, *urls):
    ids = [_job(srv, u, company=f"Company {i}") for i, u in enumerate(urls)]
    for i in ids:
        applier.enqueue(i)
    return ids


class _Clock:
    def __init__(self, monkeypatch):
        self.at = time.time()
        monkeypatch.setattr(pipeline.time, "time", lambda: self.at)


def test_a_workday_limit_holds_the_queued_jobs_on_that_shared_server_and_no_other(srv):
    applier = Applier(srv)
    first, second, other, plain = _queued(srv, applier, FAB, MARKET, OTHER, PLAIN)
    r = _pass_ends(applier, first, FAB, 429)
    assert not applier._site_free(second)
    assert applier._site_free(other) and applier._site_free(plain)
    said = applier.runs[second].reason
    assert said.startswith("Waiting: this server ") and "tries it again at " in said, said
    assert "few minutes" not in r.reason and "until " in r.reason and "Carry on" in r.reason, r.reason
    assert not r.retry_at and r.no_retry  # (the limited job itself is never tried again by itself)
    json.dumps(r.public())


def test_another_system_is_held_by_its_exact_host(srv):
    applier = Applier(srv)
    first, same, sibling = _queued(srv, applier, PLAIN, "https://careers.example.com/job/5",
                                   "https://jobs.example.com/job/6")
    _pass_ends(applier, first, PLAIN, 429)
    assert not applier._site_free(same)
    assert applier._site_free(sibling)


def test_one_tries_after_30_minutes_then_2_hours_6_hours_and_then_the_person(srv, monkeypatch):
    clock = _Clock(monkeypatch)
    applier = Applier(srv)
    ids = _queued(srv, applier, *[f"https://alphafab.wd5.myworkdayjobs.com/x/job/{i}" for i in range(6)])
    url = "https://alphafab.wd5.myworkdayjobs.com/x/job/0"
    _pass_ends(applier, ids[0], url, 429)
    for i, wait in enumerate((30 * 60, 2 * 3600, 6 * 3600), start=1):
        clock.at += wait - 60
        assert not applier._site_free(ids[i]), i
        clock.at += 120
        assert applier._site_free(ids[i]), i
        # (the one trying is under way: the rest wait for its page)
        applier._slots[ids[i]] = None
        assert not applier._site_free(ids[i + 1])
        del applier._slots[ids[i]]
        _pass_ends(applier, ids[i], url, 429)
        clock.at += 1
    clock.at += 30 * 3600
    assert applier.runs[ids[4]].status == "needs_you"
    assert "waits for you" in applier.runs[ids[4]].reason, applier.runs[ids[4]].reason
    applier.resume(ids[4])  # (their own press goes at once)
    assert applier._site_free(ids[4])


def test_a_pass_begun_before_the_hold_neither_lengthens_nor_lifts_it(srv, monkeypatch):
    clock = _Clock(monkeypatch)
    applier = Applier(srv)
    first, beside, held = _queued(srv, applier, FAB, MARKET, MARKET + "9")
    before = clock.at - 75
    _pass_ends(applier, first, FAB, 429)
    _pass_ends(applier, beside, MARKET, 429, began=before)
    clock.at += 31 * 60
    assert applier._site_free(held)


def test_a_page_that_loads_normally_releases_the_rest(srv):
    applier = Applier(srv)
    first, second, third = _queued(srv, applier, FAB, MARKET, MARKET + "9")
    _pass_ends(applier, first, FAB, 429)
    assert not applier._site_free(third)
    applier.resume(second)
    assert applier._site_free(second)
    _pass_ends(applier, second, MARKET, 200)
    assert applier._site_free(third)
    assert not applier.runs[third].reason.startswith("Waiting: this server")


def test_an_apply_goes_at_once_and_a_limit_it_meets_holds_the_others_again(srv):
    applier = Applier(srv)
    (first,) = _queued(srv, applier, FAB)
    _pass_ends(applier, first, FAB, 429)
    ids = [_job(srv, f"{MARKET}{i}", company=f"Market {i}") for i in (7, 8)]
    for i in ids:
        applier.enqueue(i, by="person")
    assert all(applier._site_free(i) for i in ids)
    _pass_ends(applier, ids[0], MARKET, 429)
    assert not applier._site_free(ids[1])


def test_the_hold_is_kept_over_a_restart_and_a_damaged_file_holds_nothing(srv, job_apply_home):
    applier = Applier(srv, keep_queue=True)
    first, second = _queued(srv, applier, FAB, MARKET)
    _pass_ends(applier, first, FAB, 429)
    again = Applier(srv, keep_queue=True)
    assert again.server_held(MARKET) and not again.server_held(OTHER)
    kept = job_apply_home / "limited-sites.json"
    for damaged in ("not json", "[1]", '{"a": 5}', " " * 100_000):
        kept.write_text(damaged, encoding="utf-8")
        assert not Applier(srv, keep_queue=True).server_held(MARKET), damaged[:20]


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_next_job_on_a_server_that_said_429_is_not_opened(srv, job_apply_home):
    site = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Refusing, status=429))
    threading.Thread(target=site.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{site.server_address[1]}"
    first, second = _job(srv, f"{at}/job/1", "Alpha Fab"), _job(srv, f"{at}/job/2", "Example Market")
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            one, two = applier.enqueue(first), applier.enqueue(second)
            await until(lambda: one.status == "needs_you" and (two.status != "queued" or two.reason) and (
                two.status != "running"), about=lambda: (one.status, two.status, two.reason))
            return one, two
        finally:
            await applier.stop()

    try:
        one, two = run(go())
    finally:
        site.shutdown()
        site.server_close()
    assert two.status == "queued" and two.reason.startswith("Waiting: this server "), (two.status, two.reason)


def _stale(applier, job_id, url, status):
    """A pass that went on in its tab as it was: the page's document came before the pass began."""
    r = applier.runs[job_id]
    tab = _Tab(url, status)
    r.pass_mono, r.pass_at = time.monotonic() + 1, time.time()
    r.page, r.url = tab, url
    r.status, r.need, r.code = "needs_you", "stuck", "try_later"
    r.reason = "The site says \u201cToo many requests.\u201d" + pipeline._LEAVE_IT
    if status == 200:
        r.status, r.need, r.code, r.reason = "ready", "", "", ""
    applier.tasks = type(applier.tasks)(t for t in applier.tasks if t[1] != job_id)
    applier._note_limit(r, "apply")


@pytest.mark.parametrize("status", [429, 200])
def test_a_page_that_came_before_the_pass_is_no_new_answer(srv, monkeypatch, status):
    clock = _Clock(monkeypatch)
    applier = Applier(srv)
    first, held = _queued(srv, applier, FAB, MARKET)
    _pass_ends(applier, first, FAB, 429)
    clock.at += 31 * 60
    _stale(applier, first, FAB, status)
    entry = applier.limits.get(server_of(FAB))
    assert entry is not None and entry["step"] == 0, entry


@pytest.mark.parametrize("said", [
    "Too many failed sign-in attempts. Try again later.", "Too Many Attempts. Try Again Later.",
    "You have submitted too many applications. Please try again later."])
def test_an_accounts_or_forms_too_many_holds_no_server(srv, said):
    applier = Applier(srv)
    first, second = _queued(srv, applier, FAB, MARKET)
    r = applier.runs[first]
    r.pass_mono, r.pass_at = time.monotonic(), time.time()
    r.page, r.url = _Tab(FAB, 200), FAB
    r.status, r.need, r.code = "needs_you", "stuck", "try_later"
    r.reason = f"Alpha Fab's site says \u201c{said}\u201d" + pipeline._LEAVE_IT
    applier._note_limit(r, "apply")
    assert applier._site_free(second), applier.runs[second].reason


@pytest.mark.parametrize("said", ["429 Too Many Requests", "You are being rate limited.", "Rate limit exceeded"])
def test_the_servers_own_words_hold_it(srv, said):
    applier = Applier(srv)
    first, second = _queued(srv, applier, FAB, MARKET)
    r = applier.runs[first]
    r.pass_mono, r.pass_at = time.monotonic(), time.time()
    r.page, r.url = _Tab(FAB, 200), FAB
    r.status, r.need, r.code = "needs_you", "stuck", "try_later"
    r.reason = f"The site says \u201c{said}\u201d" + pipeline._LEAVE_IT
    applier._note_limit(r, "apply")
    assert not applier._site_free(second)


def _to_the_last_step(srv, applier, clock, count=6):
    url = "https://alphafab.wd5.myworkdayjobs.com/x/job/"
    ids = _queued(srv, applier, *[f"{url}{i}" for i in range(count)])
    for i in range(4):
        _pass_ends(applier, ids[i], url + "0", 429)
        clock.at += 7 * 3600
    return ids


def test_after_the_last_hold_the_queued_jobs_get_a_card_each(srv, monkeypatch):
    applier = Applier(srv)
    ids = _to_the_last_step(srv, applier, _Clock(monkeypatch))
    for i in ids[4:]:
        r = applier.runs[i]
        assert (r.status, r.need, r.code) == ("needs_you", "server_limit", "server_limit"), (r.status, r.reason)
        assert "Carry on" in r.reason and "Skip" in r.reason
        assert not any(t[1] == i for t in applier.tasks)
    applier.resume(ids[4])
    assert applier._site_free(ids[4])


def test_a_watched_or_answered_job_isnt_sent_into_a_held_queue(srv, tmp_path):
    from job_apply.desk import Desk
    applier = Applier(srv)
    first, second = _queued(srv, applier, FAB, MARKET)
    applier.tasks.clear()
    _pass_ends(applier, first, FAB, 429)
    r = applier.runs[second]
    r.status, r.need, r.code, r.left, r.started = "needs_you", "stuck", "cookie_banner", True, True
    r.watch_for = {"code": "cookie_banner"}
    assert not applier._may_carry_on_now(r)
    r.need = r.code = "questions"
    desk = Desk(srv)
    desk.applier = applier
    assert not desk._carry(r)
    assert r.status == "needs_you" and not applier.tasks


@pytest.mark.parametrize("damaged", [
    '{"wd5 (Workday)":{"step":1,"at":Infinity,"until":Infinity}}',
    '{"wd5 (Workday)":{"step":1,"at":NaN,"until":NaN}}', "[" * 60000])
def test_a_damaged_file_never_stops_the_queue(srv, job_apply_home, damaged):
    (job_apply_home / "limited-sites.json").write_text(damaged, encoding="utf-8")
    applier = Applier(srv, keep_queue=True)
    assert not applier.server_held(MARKET)


def test_a_clock_set_back_holds_nothing_for_ever(srv, monkeypatch):
    clock = _Clock(monkeypatch)
    applier = Applier(srv)
    first, held = _queued(srv, applier, FAB, MARKET)
    clock.at += 30 * 86400
    _pass_ends(applier, first, FAB, 429)
    clock.at -= 30 * 86400
    assert applier._site_free(held), applier.runs[held].reason


def test_every_server_the_pass_loaded_from_is_released(srv):
    applier = Applier(srv)
    board = "https://job-boards.greenhouse.io/"
    first, second, third = _queued(srv, applier, *[f"{board}co{i}/jobs/{i}" for i in range(3)])
    _pass_ends(applier, first, board + "co0/jobs/0", 429)
    applier.resume(second)
    r = applier.runs[second]
    r.pass_mono, r.pass_at = time.monotonic(), time.time()
    tab = _Tab("https://careers.example.com/apply", 200)
    tab._ja_docs = [(time.monotonic(), board + "co1/jobs/1", 302), (time.monotonic(), tab.url, 200)]
    r.page, r.url = tab, tab.url
    r.status, r.need, r.code, r.reason = "ready", "", "", ""
    applier._note_limit(r, "apply")
    assert applier._site_free(third), applier.runs[third].reason


def test_a_held_job_is_no_work_going_and_a_queued_submit_keeps_its_words(srv):
    applier = Applier(srv)
    first, second, third = _queued(srv, applier, FAB, MARKET, MARKET + "9")
    applier.tasks.clear()
    applier.runs[third].status = "ready"
    applier.submit_now(third)
    said = applier.runs[third].reason
    applier.tasks.appendleft(("apply", second))
    _pass_ends(applier, first, FAB, 429)
    assert applier.runs[third].reason == said
    applier.tasks.remove(("submit", third))
    assert not applier.work_going()
    assert "pass_at" not in applier.runs[first].public()


def test_two_desks_dont_write_over_each_others_holds(srv, job_apply_home):
    one, two = Applier(srv, keep_queue=True), Applier(srv, keep_queue=True)
    assert not two.server_held(PLAIN)  # (read before the other wrote)
    first, plain = _queued(srv, one, FAB, PLAIN)
    two.runs.update(one.runs)
    _pass_ends(one, first, FAB, 429)
    _pass_ends(two, plain, PLAIN, 429)
    kept = json.loads((job_apply_home / "limited-sites.json").read_text(encoding="utf-8"))
    assert set(kept) == {"wd5 (Workday)", "careers.example.com"}, kept


class _Switched(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits.append(self.path)
        status = self.server.status
        body = (b"<html><body><h1>429 Too Many Requests</h1></body></html>" if status == 429 else
                b"<html><body><h1>Technician</h1><form><label>Favourite colour <input id=c required></label>"
                b"<label>Best tool <input id=t required></label>"
                b"<button type=submit>Submit application</button></form></body></html>")
        if status == "api":  # (the page loads, and its own calls are still refused)
            status = 429 if self.path == "/api" else 200
            body = (b"<html><body><h1>Technician</h1>" + getattr(self.server, "more", b"")
                    + b"<script>fetch('/api')</script></body></html>")
        elif status == "search":
            status, body = 429, b"<h1>429 Too Many Requests</h1><input type=search aria-label='Search jobs'>"
        elif status == "home":
            status, body = 200, (b"<h1>Careers</h1><h2>Welder</h2><p>Build things</p>"
                                 b"<a href='/job/2/apply'>Apply now</a>")
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("sent", [False, True])
def test_carry_on_for_the_limited_job_opens_its_page_afresh_unless_something_may_have_gone(srv, monkeypatch, sent):
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Switched)
    site.status, site.hits = 429, []
    threading.Thread(target=site.serve_forever, daemon=True).start()
    job = _job(srv, f"http://127.0.0.1:{site.server_address[1]}/job/1")
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            one = applier.enqueue(job)
            await until(lambda: one.status not in ("queued", "running"), about=lambda: (one.status, one.reason))
            assert one.status == "needs_you", (one.status, one.reason)
            if sent:
                one.email_step = True
            site.status, before, passes = 200, len(site.hits), applier._began
            applier.resume(job)
            await until(lambda: applier._began > passes and one.status not in ("queued", "running")
                        and not applier._slots, about=lambda: (one.status, one.reason))
            return site.hits[before:], one, applier.limits.get("127.0.0.1")
        finally:
            await applier.stop()

    try:
        hits, one, entry = run(go())
    finally:
        site.shutdown()
        site.server_close()
    if sent:
        assert "/job/1" not in hits and entry is not None and entry["step"] == 0, (hits, entry)
    else:
        assert "/job/1" in hits and entry is None, (hits, entry, one.reason)


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_jobs_held_for_too_many_requests_arent_said_as_being_filled(srv, job_apply_home):
    desk, jobs = _stopped_desk(srv, {"Example A": dict(status="queued")})
    desk.applier.runs[jobs["Example A"]].reason = (
        "Waiting: this server answered that it has had too many requests. The desk tries it again at 3:40 PM.")

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#queue-list")
                return await page.inner_text("#next"), await page.inner_text("#queue-card"), await page.inner_text(
                    "#work")
        finally:
            await desk.stop()

    ahead, card, work = run(go())
    assert "filling" not in ahead and "too many requests" in ahead, ahead
    assert "Starting soon" not in card, card
    assert "1 held" in work, work


class _Moved(_Switched):
    def do_GET(self):
        if self.path == "/old":
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_address[1]}/new")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            super().do_GET()


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_server_that_redirects_elsewhere_is_released_in_a_real_browser(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Moved)
    site.status, site.hits = 200, []
    threading.Thread(target=site.serve_forever, daemon=True).start()
    job = _job(srv, f"http://127.0.0.1:{site.server_address[1]}/old")
    applier = Applier(srv)
    applier.limits.met("127.0.0.1", time.time() - 10)

    async def go():
        applier.start()
        try:
            one = applier.enqueue(job, by="person")
            await until(lambda: one.status not in ("queued", "running") and not applier._slots,
                        about=lambda: (one.status, one.reason))
            return one, applier.limits.get("127.0.0.1")
        finally:
            await applier.stop()

    try:
        one, entry = run(go())
    finally:
        site.shutdown()
        site.server_close()
    assert entry is None, (entry, one.status, one.reason)


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("how", ["reloaded", "another_step", "another_site", "answered_since", "email_twice",
                                 "sent_since", "pressed_before"])
def test_carry_on_after_a_limit_never_loads_over_what_the_person_did(srv, monkeypatch, how):
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Switched)
    site.status, site.hits = 429, []
    threading.Thread(target=site.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{site.server_address[1]}"
    job = _job(srv, at + "/job/1")
    applier = Applier(srv)

    async def carry_on(one):
        passes = applier._began
        applier.resume(job)
        await until(lambda: applier._began > passes and one.status not in ("queued", "running")
                    and not applier._slots, about=lambda: (one.status, one.reason))

    async def typed(page):
        await page.fill("#c", "typed by me")
        await page.fill("#t", "saw")

    async def go():
        applier.start()
        try:
            one = applier.enqueue(job)
            await until(lambda: one.status not in ("queued", "running") and not applier._slots,
                        about=lambda: (one.status, one.reason))
            page = one.page
            site.status = 200
            if how in ("email_twice", "sent_since", "pressed_before"):
                if how == "email_twice":
                    one.email_step = True
                elif how == "sent_since":
                    one.maybe_sent = "Continue"
                else:
                    one.pressed_before = True
                before = len(site.hits)
                for _ in range(2):
                    await carry_on(one)
                    one.email_step = False  # (as a later pass's first lap does)
                    assert (one.need, one.code) == ("server_limit", "server_limit"), (one.status, one.reason)
                    assert "Reload the page" in one.reason and site.hits[before:] == [], (one.reason, site.hits)
                return
            if how == "reloaded":
                await page.reload()
            elif how == "another_step":
                await page.goto(at + "/job/1?draft=2")
            elif how == "another_site":
                await page.goto(at.replace("127.0.0.1", "localhost") + "/other")
            else:  # answered_since: the first Carry on loads it afresh; a later one is over what they typed
                await carry_on(one)
                assert one.status == "needs_you", (one.status, one.reason)
                page = one.page
            await typed(page)
            before = len(site.hits)
            await carry_on(one)
            assert await page.input_value("#c") == "typed by me", (how, one.reason)
            assert site.hits[before:] == [], (how, site.hits[before:], one.reason)
        finally:
            await applier.stop()

    try:
        run(go())
    finally:
        site.shutdown()
        site.server_close()


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_page_that_loads_but_whose_calls_are_still_refused_meets_the_limit_again(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Switched)
    site.status, site.hits = 429, []
    threading.Thread(target=site.serve_forever, daemon=True).start()
    job = _job(srv, f"http://127.0.0.1:{site.server_address[1]}/job/1")
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            one = applier.enqueue(job)
            await until(lambda: one.status not in ("queued", "running") and not applier._slots,
                        about=lambda: (one.status, one.reason))
            site.status, passes = "api", applier._began
            applier.resume(job)
            await until(lambda: applier._began > passes and one.status not in ("queued", "running")
                        and not applier._slots, about=lambda: (one.status, one.reason))
            return one, applier.limits.get("127.0.0.1")
        finally:
            await applier.stop()

    try:
        one, entry = run(go())
    finally:
        site.shutdown()
        site.server_close()
    assert entry is not None and one.limited and one.code == "server_limit", (entry, one.code, one.reason)


def test_the_last_step_lapses_after_a_week(srv, monkeypatch):
    clock = _Clock(monkeypatch)
    applier = Applier(srv)
    _to_the_last_step(srv, applier, clock)
    clock.at += 5 * 24 * 3600
    assert applier.server_held(FAB)
    clock.at += 3 * 24 * 3600
    assert not applier.server_held(FAB)


@pytest.mark.parametrize("by_you", [False, True])
def test_a_restarts_jobs_all_left_to_the_person_end_the_restarts_pause(srv, monkeypatch, job_apply_home, by_you):
    clock = _Clock(monkeypatch)
    first = Applier(srv, keep_queue=True)
    first.restore()
    _to_the_last_step(srv, first, clock)
    first._save_queue()
    applier = Applier(srv, keep_queue=True)
    applier._queue_owner = True
    applier._restore_queue()
    if by_you:
        applier.pause_queue()
    applier._site_holds_said()
    for r in list(applier.runs.values()):
        if r.status == "queued":
            applier._left_to_the_person(r)
    assert not applier.tasks and applier.paused is by_you, (applier.tasks, applier.paused)


def test_what_may_have_gone_is_kept_as_the_limit_is_met(srv):
    applier = Applier(srv)
    first, = _queued(srv, applier, FAB)
    applier.runs[first].email_step = True
    r = _pass_ends(applier, first, FAB, 429)
    assert r.limited and r.limit_sent


def _limited_job(srv, monkeypatch, play, first=429, path="/careers/job/1", more=b""):
    """A job met by a limit in a real browser, then `play(one, site, at, carry_on)`."""
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Switched)
    site.status, site.hits, site.more = first, [], more
    threading.Thread(target=site.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{site.server_address[1]}"
    job = _job(srv, at + path)
    applier = Applier(srv)

    async def go():
        applier.start()

        async def rests(passes):
            await until(lambda: applier._began > passes and one.status not in ("queued", "running")
                        and not applier._slots, about=lambda: (one.status, one.reason))

        async def carry_on():
            passes = applier._began
            site.hits.clear()
            applier.resume(job)
            await rests(passes)
        try:
            one = applier.enqueue(job)
            await rests(0)
            await play(one, site, at, carry_on)
        finally:
            await applier.stop()

    try:
        run(go())
    finally:
        site.shutdown()
        site.server_close()


browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


@browser
def test_an_email_that_may_have_gone_is_remembered_as_the_limit_is_met_again(srv, monkeypatch):
    async def play(one, site, at, carry_on):
        one.email_step, one.limit_sent, site.status = True, "sent", "api"
        await one.page.reload()
        for _ in range(3):
            await carry_on()
            assert "/careers/job/1" not in site.hits, (site.hits, one.reason)
            assert one.status == "needs_you", (one.status, one.reason)
    _limited_job(srv, monkeypatch, play, more=b"<script>setInterval(() => fetch('/api'), 400)</script>")


@browser
def test_on_the_sites_home_after_an_email_no_other_jobs_apply_is_pressed(srv, monkeypatch):
    async def play(one, site, at, carry_on):
        one.email_step, one.limit_sent, site.status = True, "sent", "home"
        await one.page.goto(at + "/careers")
        for _ in range(2):
            await carry_on()
            assert not any("job" in h for h in site.hits) and one.code == "server_limit", (site.hits, one.reason)
    _limited_job(srv, monkeypatch, play)


@browser
@pytest.mark.parametrize("box", [
    "<iframe id=e></iframe>"
    "<script>document.getElementById('e').contentDocument.body.contentEditable = true</script>",
    "<div id=e></div><script>{const r = document.getElementById('e').attachShadow({mode: 'closed'}); "
    "r.innerHTML = '<input>'; window.typedIn = r.firstChild}</script>",
    "<div id=e role=slider aria-valuenow=0 onclick='this.setAttribute(\"aria-valuenow\", 4)'>*****</div>",
], ids=["frame", "shadow", "slider"])
def test_words_typed_where_the_desk_cant_read_are_never_loaded_over(srv, monkeypatch, box):
    async def play(one, site, at, carry_on):
        site.status = "api"
        await carry_on()
        assert one.code == "server_limit", (one.code, one.reason)
        await one.page.evaluate("window.here = 1; (window.typedIn || document.getElementById('e')).focus()")
        await one.page.click("#e")
        await one.page.keyboard.type("typed by me")
        for _ in range(2):
            await carry_on()
            assert await one.page.evaluate("window.here") == 1 and "/careers/job/1" not in site.hits, site.hits
            assert "Reload the page" in one.reason, one.reason
        site.status = 200  # (and a reload of theirs is the way on)
        await one.page.reload()
        await carry_on()
        assert one.need == "questions", (one.need, one.reason)
    _limited_job(srv, monkeypatch, play, more=box.encode())


@browser
@pytest.mark.parametrize("gone", ["account", "sent"])
def test_with_its_tab_closed_an_account_alone_doesnt_end_the_job(srv, monkeypatch, gone):
    async def play(one, site, at, carry_on):
        one.accounts_tried, one.limit_sent, site.status = 1, gone, 200
        await one.page.close()
        await carry_on()
        assert ("/careers/job/1" in site.hits) == (gone == "account"), (site.hits, one.reason)
    _limited_job(srv, monkeypatch, play)


@browser
def test_a_refusal_with_a_search_box_says_the_limit_each_time(srv, monkeypatch):
    async def play(one, site, at, carry_on):
        for _ in range(3):
            assert "too many requests" in one.reason.lower(), one.reason
            await carry_on()
        site.status = 200
        await carry_on()
        assert one.need == "questions", (one.need, one.reason)
    _limited_job(srv, monkeypatch, play, first="search")

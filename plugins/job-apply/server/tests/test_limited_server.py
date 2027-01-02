"""A server that answers "too many requests" (a real desk's Workday): the other queued jobs on it are held, one tries
when the hold ends, and a page that loads normally releases them."""
import functools
import json
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

from conftest import browser_available, run
from job_apply import pipeline
from job_apply.pipeline import Applier, Run
from test_pipeline import until
from test_site_refusing import _Refusing

FAB = "https://alphafab.wd5.myworkdayjobs.com/en-US/Careers/job/1"
MARKET = "https://examplemarket.wd5.myworkdayjobs.com/External/job/2"
OTHER = "https://examplemarket.wd1.myworkdayjobs.com/External/job/3"
PLAIN = "https://careers.example.com/job/4"


class _Tab:
    def __init__(self, url, status):
        self.url, self._ja_status = url, status

    def is_closed(self):
        return False


def _job(srv, url, company="Alpha Fab"):
    return srv.add_job(url=url, title="Technician", company=company)["job"]["id"]


def _pass_ends(applier, job_id, url, status=200, began=None):
    """A pass of this job's that has just ended on a page that came with `status`."""
    r = applier.runs[job_id]
    r.page, r.url = _Tab(url, status), url
    r.pass_at = time.time() if began is None else began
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
    assert not applier._site_free(ids[4])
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

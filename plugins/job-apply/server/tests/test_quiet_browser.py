"""The quiet browser, one wall and one check, one notice (the owner's words: the desk "takes your computer for 15
minutes at a time"). A: settings.quiet_browser (on unless turned off): the desk never brings a tab or its window to the
front by itself, and a job that needs the person is still theirs on the desk's page; their own presses (Show in
browser, a round) still do. B: while a job waits on a bot check or CAPTCHA, no other job of its site or employer
starts. C: bot checks and CAPTCHAs are said together, once nothing else is going. D: a check's card offers the posting
in the person's own browser. Made-up employers only: the repo is public."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from conftest import browser_available, open_desk, person_browser, run
from test_desk import _stopped_desk

from job_apply import config, phone
from job_apply.desk import Desk
from job_apply.pipeline import Applier, Run

TEMPLATE = Path(__file__).parents[2] / "templates" / "profile.example.yaml"


def _tab(fronted: list, name: str):
    async def front():
        fronted.append(name)
    return SimpleNamespace(is_closed=lambda: False, bring_to_front=front, url=f"https://{name}.example/signin")


def _set(quiet: bool) -> None:
    config.set_setting("quiet_browser", quiet)


# ------------------------------------------------------------------ A: the setting


def test_quiet_browser_is_on_unless_the_profile_turns_it_off():
    assert config.Settings.from_dict({}).quiet_browser is True
    assert config.Settings.from_dict({"quiet_browser": True}).quiet_browser is True
    for off in (False, "no", "off", "false"):
        assert config.Settings.from_dict({"quiet_browser": off}).quiet_browser is False, off
    assert not any("quiet_browser" in w for w in config.Settings.from_dict({"quiet_browser": False}).warnings)
    assert "quiet_browser" in config.KNOWN_SETTINGS


def test_the_profile_template_says_the_browser_is_quiet_in_plain_words():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert yaml.safe_load(text)["settings"]["quiet_browser"] is True
    line = text.splitlines().index("  quiet_browser: true")
    comment = text.splitlines()[line - 1]
    assert comment.startswith("  # ") and "front" in comment and "never hidden" in comment


# ------------------------------------------------------------------ A: what comes to the front


def test_a_quiet_desk_brings_no_tab_to_the_front_at_a_stop_and_one_that_isnt_quiet_does(srv):
    """Both modes: the same stop. Quiet (the default): its tab stays where it is, though the job is the person's all
    the same. quiet_browser: false: the tab comes up as before."""
    applier = Applier(srv)
    fronted: list = []
    job = srv.add_job(url="https://acme.example/job", title="FSE", company="Acme")["job"]["id"]
    r = applier.runs[job] = Run(job, "FSE", "Acme", status="running", page=_tab(fronted, "acme"))
    run(applier._bring_forward(r))
    applier._pause(r, "bot_check", "A check.", code="bot_check")
    assert fronted == [] and r.status == "needs_you" and r.need == "bot_check" and not applier._behind
    _set(False)
    run(applier._bring_forward(r))
    assert fronted == ["acme"]


def test_a_quiet_desk_keeps_its_bookkeeping_for_a_job_behind_the_one_the_person_is_at(srv):
    """The review of jobs at once, quiet: a job that pauses while the person is at another's tab in a round is still put
    behind it (_behind) and taken off when its turn comes (_front_next); no tab comes up."""
    applier = Applier(srv)
    fronted: list = []
    jobs = [srv.add_job(url=f"https://{n}.example/job", title="FSE", company=n.title())["job"]["id"]
            for n in ("acme", "litho")]
    in_round = applier.runs[jobs[0]] = Run(jobs[0], "FSE", "Acme", status="ready", page=_tab(fronted, "acme"))
    under_way = applier.runs[jobs[1]] = Run(jobs[1], "FSE", "Litho", status="running", page=_tab(fronted, "litho"))
    applier.start_round(in_round.job_id)
    run(applier._bring_forward(under_way))
    applier._pause(under_way, "stuck", "The page didn't move on.", code="step_not_saved")
    assert fronted == [] and under_way.job_id in applier._behind  # (the bookkeeping is as ever)
    applier.end_round()
    run(applier._front_next())
    assert fronted == [] and not applier._behind and under_way.status == "needs_you"


def test_a_quiet_desk_brings_a_blocker_up_in_no_tab_but_carries_on_with_its_wait(srv):
    """The tick's blocker branch, quiet: the job behind another (_behind) leaves it once its turn comes and its idle
    wait begins then, as before; no tab is brought up."""
    applier = Applier(srv)
    fronted: list = []
    jobs = [srv.add_job(url=f"https://{n}.example/job", title="FSE", company=n.title())["job"]["id"]
            for n in ("acme", "litho")]
    a, b = (Run(j, "FSE", c, status="running") for j, c in zip(jobs, ("Acme", "Litho")))
    applier.runs = {a.job_id: a, b.job_id: b}
    a.page, b.page = _tab(fronted, "acme"), _tab(fronted, "litho")

    async def not_moved(r):
        return False

    async def sleep(seconds):
        pass

    async def go():
        await applier._bring_forward(a)
        applier._pause(a, "sign_in", "Sign in there.", code="account_theirs")
        await applier._bring_forward(b)
        applier._pause(b, "sign_in", "Sign in there.", code="account_theirs")
        b.active_at -= 3600
        a.active_at -= 3600
        applier.later(a.job_id)
        applier._moved_on, applier._sleep = not_moved, sleep
        await applier._tick()

    run(go())
    assert fronted == [], fronted
    assert b.blocking and not b.left and time.time() - b.active_at < 60 and not applier._behind


def test_the_persons_own_presses_still_bring_a_tab_up_when_the_desk_is_quiet(srv, monkeypatch):
    """Show in browser (and a round's step, which is the same press: the desk's "round" action) is theirs: the tab comes
    up, quiet or not; a closed tab says so."""
    monkeypatch.setattr(srv.browser, "lost", lambda tab: "closed" if tab.is_closed() else "")
    applier = Applier(srv)
    fronted: list = []
    job = srv.add_job(url="https://acme.example/job", title="FSE", company="Acme")["job"]["id"]
    applier.runs[job] = Run(job, "FSE", "Acme", status="needs_you", need="bot_check", left=True,
                            page=_tab(fronted, "acme"))
    assert run(applier.focus(job)) is True and fronted == ["acme"]
    applier.start_round(job)  # (a round's step: focus, then this)
    assert applier.round_job == job and fronted == ["acme"]  # (the round itself raises nothing more)
    applier.runs[job].page = SimpleNamespace(is_closed=lambda: True)
    assert run(applier.focus(job)) is False


def test_the_settings_route_takes_the_quiet_switch_and_still_refuses_the_others(srv, job_apply_home):
    from test_desk_settings import CANT, _calls, _desk

    asks = [("POST", "/api/profile/settings", {"key": "quiet_browser", "value": False}),
            ("POST", "/api/profile/settings", {"key": "quiet_browser", "value": "off"}),
            ("POST", "/api/profile/settings", {"key": "headless", "value": True}),
            ("POST", "/api/profile/settings", {"key": "auto_submit_ats", "value": ["workday"]}),
            ("POST", "/api/profile/settings", {"key": "submit_mode", "value": "auto"}),
            ("GET", "/api/state", None)]
    said = _calls(_desk(srv), asks)
    assert said[0][0] == 200 and said[0][1]["quiet_browser"] is False
    assert yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))["settings"][
        "quiet_browser"] is False
    assert said[1] == (400, {"error": "That switch is either on or off."})
    assert said[2] == (400, {"error": CANT}) and said[3] == (400, {"error": CANT})
    assert said[4][0] == 400
    assert said[5][1]["settings"]["quiet_browser"] is False


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_settings_page_has_the_quiet_switch_and_a_job_that_needs_them_still_shows_on_it(srv, job_apply_home):
    """Quiet: the switch is on its Applying panel, in the words the owner gave, and a job stopped on a bot check is
    still a card under Needs you, counted in the page's title, with its Show in browser button."""
    desk, jobs = _stopped_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check", left=True)})

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "settings/applying")
                row = await page.evaluate("""() => ({name: document.getElementById('set-quiet-name').textContent,
                  said: document.getElementById('set-quiet-said').textContent,
                  on: document.getElementById('set-quiet').checked,
                  panel: document.getElementById('set-quiet').closest('.spanel').dataset.panel})""")
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#needs > .task")
                card = await page.evaluate("""() => ({title: document.title,
                  who: document.querySelector('#needs > .task h3').innerText,
                  show: !!document.querySelector('#needs [data-job-act=show]')})""")
                await browser.close()
                return row, card
        finally:
            await desk.stop()

    row, card = run(go())
    assert row["name"] == "Keep the desk's browser in the background" and row["on"] is True
    assert row["panel"] == "applying"
    assert "never brings the desk's browser window or one of its tabs to the front" in row["said"]
    assert card["title"].startswith("(1) ") and "Example Bot" in card["who"] and card["show"], card


def test_the_safety_line_and_the_bot_check_words_promise_no_tab_that_comes_up(srv):
    from job_apply import pipeline

    said = json.dumps({line["key"]: line["said"] for line in Desk(srv).safety()["lines"]}["bot_checks"])
    assert "brings its tab" not in said and "tab up for you" not in said
    assert "never solves a CAPTCHA" in said and "Show in browser" in said
    assert "tab up" not in pipeline._BOT_CHECK_SAYS and "brought" not in pipeline._BOT_CHECK_SAYS


# ------------------------------------------------------------------ B: one wall, one check


def _wall(srv, need="bot_check", others=True):
    """A desk whose first job waits on a check at Example Fab's site, with one more of Example Fab's queued (its own
    page), one of Example Litho's, and one of Example Fab's on a job board (its employer, not its site)."""
    a = Applier(srv)
    fab = [srv.add_job(url=f"https://careers.examplefab.com/jobs/{i}", title=f"Technician {i}",
                       company="Example Fab")["job"]["id"] for i in range(2)]
    litho = srv.add_job(url="https://careers.examplelitho.com/jobs/1", title="Technician",
                        company="Example Litho")["job"]["id"]
    board = srv.add_job(url="https://jobs.exampleboard.com/view/1", title="Technician",
                        company="Example Fab")["job"]["id"]
    wall = Run(fab[0], "Technician 0", "Example Fab", status="running", started=True,
               url="https://careers.examplefab.com/jobs/0")
    a.runs[wall.job_id] = wall
    a._pause(wall, need, "A check.", code=need)
    queued = Run(fab[1], "Technician 1", "Example Fab", status="queued", url="https://careers.examplefab.com/jobs/1")
    a.runs[queued.job_id] = queued
    if others:
        a.enqueue(litho)
        a.enqueue(board)
    return a, wall, queued, litho, board


def test_a_forms_captcha_before_submit_holds_no_other_job_and_a_shared_host_holds_only_its_own_employer(srv):
    """The review of Dec 14: a filled form's CAPTCHA held every other job there from even being filled, and a bot
    check on a job system's one host (Lever's, Greenhouse's) held every employer on it."""
    a, wall, queued, litho, board = _wall(srv, "captcha")
    assert a._site_free(queued.job_id) and a._site_free(board) and queued.reason == ""
    b = Applier(srv)
    ids = [srv.add_job(url=f"https://jobs.lever.co/{who.split()[1].lower()}/{n}", title="Technician",
                       company=who)["job"]["id"]
           for n, who in enumerate(("Example Etch", "Example Wafer", "Example Etch"))]
    first = Run(ids[0], "Technician", "Example Etch", status="running", started=True,
                url="https://jobs.lever.co/etch/0")
    b.runs[first.job_id] = first
    b._pause(first, "bot_check", "A check.", code="bot_check")
    b.enqueue(ids[1])
    b.enqueue(ids[2])
    assert b._site_free(ids[1]) and not b._site_free(ids[2])  # (another employer goes on; its own waits)


def test_a_quiet_desk_keeps_in_front_only_a_tab_the_person_went_to(srv, loop, monkeypatch):
    """The review of Dec 14: a sign-in holding the queue, never brought up, was still the tab put back in front of
    each new tab another job opened (BrowserSession.keep_front, _refront)."""
    a = Applier(srv)
    job = srv.add_job(url="https://careers.examplefab.com/jobs/9", title="Technician", company="Example Fab")["job"]
    run = Run(job["id"], "Technician", "Example Fab", status="running", started=True, url=job["url"])
    run.page = _tab([], "fab")
    monkeypatch.setattr(srv.browser, "lost", lambda tab: "")
    a.runs[run.job_id] = run
    a._pause(run, "sign_in", "Sign in.", code="sign_in")
    assert run.blocking and a._front_tab() is None
    assert loop.run_until_complete(a.focus(run.job_id)) and a._front_tab() is run.page


@pytest.mark.parametrize("need", ["bot_check"])
def test_while_a_job_waits_on_a_check_no_other_job_of_its_site_or_employer_starts(srv, need):
    a, wall, queued, litho, board = _wall(srv, need)
    assert wall.status == "needs_you" and wall.need == need and not wall.blocking
    assert not a._site_free(queued.job_id) and not a._site_free(board)  # (its site; its employer on a job board)
    assert a._site_free(litho)  # (another employer goes on)
    assert queued.reason == ("Waiting: Example Fab's site is asking for a check on another of your applications. "
                             "This one goes once that's done.")
    assert a.runs[queued.job_id] is queued and not a._site_free(board)
    assert a.runs.get(board) is None or a.runs[board].reason.startswith("Waiting: Example Fab's site is asking")
    a.pressed.add(queued.job_id)  # (the person's own Carry on for it still goes)
    assert a._site_free(queued.job_id) and queued.reason == ""


def test_a_held_job_goes_once_the_check_is_passed_or_its_job_skipped(srv):
    a, wall, queued, litho, board = _wall(srv)
    assert not a._site_free(queued.job_id)
    wall.status = "queued"  # (past the check: it carries on)
    a._site_holds_said()
    assert a._site_free(queued.job_id) and queued.reason == ""
    wall.status, wall.need = "needs_you", "bot_check"
    assert not a._site_free(queued.job_id)
    run(a.skip(wall.job_id))  # (skipped, or removed from the queue)
    assert wall.status == "skipped" and a._site_free(queued.job_id)


def test_two_jobs_waiting_on_checks_at_one_employer_never_hold_each_other(srv):
    """The one that began waiting first holds the other, never the reverse: a passed check is carried on, then the
    next."""
    a, wall, queued, litho, board = _wall(srv)
    second = a.runs[queued.job_id]
    second.status, second.need, second.left, second.paused_at = "needs_you", "bot_check", True, wall.paused_at + 5
    assert a._left_on_site(wall) is None  # (the first isn't held by the later one)
    assert a._left_on_site(second) is wall


def test_the_queue_just_waits_when_every_job_left_is_held_by_a_check(srv):
    """Never a deadlock, never a start: with only held jobs queued the tick begins none, and the checks' notice may go
    (nothing else is going)."""
    a, wall, queued, litho, board = _wall(srv, others=False)
    a.enqueue(queued.job_id)
    started: list = []
    a._run_task = lambda kind, r: started.append(r.job_id)

    async def sleep(seconds):
        pass

    a._sleep = sleep
    assert a.work_going() is False
    run(a._tick())
    assert started == [] and not a._slots and ("apply", queued.job_id) in a.tasks
    assert a.work_going() is False
    a.runs[litho] = Run(litho, "Technician", "Example Litho", status="queued")
    a.enqueue(litho)
    assert a.work_going() is True  # (another employer's job can start)


# ------------------------------------------------------------------ C: one notice


def _applier(*runs: Run, going: bool = False) -> SimpleNamespace:
    return SimpleNamespace(runs={r.job_id: r for r in runs}, letters=False, letters_problem=None, mail_problem=None,
                           mail_wait=lambda r: ("", ""), work_going=lambda: going)


def _alerts(applier):
    alerts = phone.PhoneAlerts(applier, lambda: None)
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content.decode("utf-8"))
        return httpx.Response(200, json={"id": "x"}, request=request)

    alerts.transport = httpx.MockTransport(handler)
    return alerts, sent


def _settings(**settings) -> config.Settings:
    return config.Settings.from_dict({"submit_mode": "review", "phone_summary_at": "off", **settings})


def _stop(job_id, need="bot_check", status="needs_you"):
    return Run(job_id, "Field Technician", "Example Fab", status=status, need=need, reason="Solve the check")


@pytest.fixture
def _topic(monkeypatch):
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT", raising=False)
    monkeypatch.delenv("JOB_APPLY_LIVE_TEST_IDENTITY", raising=False)
    monkeypatch.setenv("JOB_APPLY_SECRET_NTFY_TOPIC", "jobdesk-" + "T" * 24)


def test_phone_checks_wait_while_other_jobs_are_going_then_one_message_says_how_many(_topic, monkeypatch, loop):
    monkeypatch.setattr(phone, "topic", lambda: "jobdesk-" + "T" * 24)
    going = {"on": True}
    applier = _applier()
    applier.work_going = lambda: going["on"]
    alerts, sent = _alerts(applier)
    settings = _settings()
    run(alerts.tick(settings, now=1000.0))  # (the first look: what waits now is not news)
    applier.runs[1], applier.runs[2] = _stop(1), _stop(2, "captcha")
    applier.runs[3] = _stop(3, "sign_in")
    run(alerts.tick(settings, now=1010.0))
    run(alerts.tick(settings, now=1030.0))
    # (the sign-in goes as it always did; the two checks wait while other jobs are being filled)
    assert sent == ["A job needs you: a sign-in"], sent
    run(alerts.tick(settings, now=1500.0))
    assert len(sent) == 1
    going["on"] = False  # nothing else running or startable
    run(alerts.tick(settings, now=1600.0))
    assert sent[1:] == ["2 checks are waiting for you: press Start on Home to go through them"], sent
    run(alerts.tick(settings, now=1700.0))
    assert len(sent) == 2  # (once)


def test_phone_checks_go_after_ten_minutes_whatever_is_going_and_one_reads_naturally(_topic, monkeypatch, loop):
    monkeypatch.setattr(phone, "topic", lambda: "jobdesk-" + "T" * 24)
    applier = _applier(going=True)
    alerts, sent = _alerts(applier)
    settings = _settings()
    run(alerts.tick(settings, now=1000.0))
    applier.runs[1] = _stop(1)
    run(alerts.tick(settings, now=1010.0))
    run(alerts.tick(settings, now=1010.0 + phone.CHECKS_WAIT - 1))
    assert sent == []
    run(alerts.tick(settings, now=1010.0 + phone.CHECKS_WAIT + 1))
    assert sent == ["1 check is waiting for you: press Start on Home to go through it"], sent


def test_phone_alerts_stay_off_in_practice_mode(_topic, monkeypatch, loop):
    monkeypatch.setattr(phone, "topic", lambda: "jobdesk-" + "T" * 24)
    applier = _applier()
    alerts, sent = _alerts(applier)
    settings = _settings(submit_mode="dry_run")
    run(alerts.tick(settings, now=1000.0))
    applier.runs[1] = _stop(1)
    run(alerts.tick(settings, now=1100.0))
    run(alerts.tick(settings, now=1200.0))
    assert sent == []


_FAKE_NOTIFICATIONS = """
  window.__told = [];
  class FakeNotification {
    constructor(title, opts) { window.__told.push([title, (opts || {}).body || ""]); }
    close() {}
  }
  FakeNotification.permission = "granted";
  FakeNotification.requestPermission = async () => "granted";
  window.Notification = FakeNotification;
"""


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_desktop_notices_for_checks_are_gathered_into_one(srv, job_apply_home):
    """The page's desktop notices: a new bot check or CAPTCHA says nothing while another job is going; once none is
    (state.work_going false), one notice for all that wait. Another kind of stop is said as it comes."""
    desk, jobs = _stopped_desk(srv, {"Example Quiet": dict(status="needs_you", need="stuck")})
    desk.applier.work_going = lambda: True

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await page.add_init_script(_FAKE_NOTIFICATIONS)
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#needs > .task")
                await page.wait_for_function("() => announced !== null")
                for i, need in enumerate(("bot_check", "captcha")):
                    job = srv.add_job(url=f"https://example.com/c{i}", title="Technician",
                                      company=f"Example Check {i}")["job"]["id"]
                    r = Run(job, "Technician", f"Example Check {i}", status="needs_you", need=need, left=True,
                            reason="Check.")
                    r.paused_at = 2000.0 + i
                    desk.applier.runs[job] = r
                    desk.listings.append({"company": r.company, "title": "Technician",
                                          "url": f"https://example.com/c{i}", "location": "Phoenix, AZ",
                                          "fit": desk.listings[0]["fit"]})
                other = srv.add_job(url="https://example.com/s", title="Technician",
                                    company="Example Stuck")["job"]["id"]
                desk.applier.runs[other] = Run(other, "Technician", "Example Stuck", status="needs_you", need="stuck",
                                               reason="Stuck.")
                desk.listings.append({"company": "Example Stuck", "title": "Technician", "url": "https://example.com/s",
                                      "location": "Phoenix, AZ", "fit": desk.listings[0]["fit"]})
                await page.wait_for_function("() => window.__told.some(([t]) => t.startsWith('Example Stuck'))",
                                             timeout=30000)
                await page.wait_for_timeout(500)
                during = await page.evaluate("() => window.__told")
                desk.applier.work_going = lambda: False
                await page.wait_for_function("() => window.__told.some(([t]) => t === 'Job Desk')", timeout=30000)
                after = await page.evaluate("() => window.__told")
                await browser.close()
                return during, after
        finally:
            await desk.stop()

    during, after = run(go())
    assert [t for t, _ in during] == ["Example Stuck needs you"], during
    notices = [b for t, b in after if t == "Job Desk"]
    assert notices == ["2 checks are waiting for you: press Start on Home to go through them"], after
    assert not any("bot check to solve" in t or "CAPTCHA to solve" in t for t, _ in after)


# ------------------------------------------------------------------ D: the way out on a check's card


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_check_card_offers_the_posting_in_the_persons_own_browser(srv, job_apply_home):
    desk, jobs = _stopped_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check", left=True),
                                     "Example Captcha": dict(status="needs_you", need="captcha"),
                                     "Example Stuck": dict(status="needs_you", need="stuck")})

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#needs > .task")
                got = await page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.task')].map((t) =>
                  [t.querySelector('h3 .small').innerText.replace('·', '').trim(),
                   [...t.querySelectorAll('[data-own-browser]')].map((p) => [p.innerText,
                     [...p.querySelectorAll('a')].map((a) => [a.innerText, a.getAttribute('href'), a.target])])]))""")
                await browser.close()
                return got
        finally:
            await desk.stop()

    got = run(go())
    words = "If the check keeps coming back here, apply in your own browser: Open the posting"
    index = {"Example Bot": 0, "Example Captcha": 1}
    for who, i in index.items():
        [[said, links]] = got[who]
        assert said == words and links == [["Open the posting", f"https://example.com/{i}", "_blank"]], got
    assert got["Example Stuck"] == []


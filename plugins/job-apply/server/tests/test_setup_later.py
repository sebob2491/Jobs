"""Passwords and codes when they're needed: Apply makes the job sites' passwords, the consents say so in short, a card
stopped for an emailed code offers the app password, and setup ends at the consents. Made-up people only."""

import asyncio
import json
import logging
import re
import time

import httpx
import pytest
import yaml
from conftest import browser_available, open_desk, person_browser, run
from test_autopilot import NOON, Clock, listing, profile_with, wanted
from test_desk import _fit, _stopped_desk
from test_setup_first_run import _next, _open_by_hand, _own_profile
from test_setup_kept import _closed, _go
from test_setup_meanwhile import CITIZEN, VISA, _right, _saved_right, _write

from job_apply import config, mailbox, vault
from job_apply.desk import Desk

needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser")

WORKDAY = "https://acme.wd1.myworkdayjobs.com/External/job/1"
SECOND = "https://beta.wd5.myworkdayjobs.com/External/job/2"
SF = "https://careers.example.com/job/3/"
ICIMS = "https://careers-example.icims.com/jobs/4/x/job"


def _rows():
    return [{"url": u, "ats": ats, "title": f"Tech {n}", "company": f"Acme {n}", "location": "Chandler, AZ",
             "fit": _fit(80, recommended=True, facts={"read": True, "level": ""})}
            for n, (u, ats) in enumerate(((WORKDAY, "workday"), (SECOND, "workday"), (SF, "successfactors"),
                                          (ICIMS, "icims")), 1)]


def _desk_json(home, **said):
    (home / "desk.json").write_text(json.dumps(said), encoding="utf-8")


@pytest.fixture
def accounts(job_apply_home):
    profile_with(job_apply_home, "settings.manage_accounts", True)
    _desk_json(job_apply_home, makes_passwords=True)  # (the person said yes to the passwords)
    return job_apply_home


def _desk(srv) -> Desk:
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.listings = _rows()
    return desk


def _post(desk, path, body):
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", timeout=20, trust_env=False) as c:
                return (await c.post(path, json=body, headers={"x-desk-token": desk.token})).json()
        finally:
            await desk.stop()

    return run(go())


def test_apply_makes_each_job_systems_password_the_batch_lacks_and_replaces_none(srv, accounts, caplog):
    config.save_site_password("icims_password", "typed-by-the-person")
    desk = _desk(srv)
    caplog.set_level(logging.DEBUG)
    out = _post(desk, "/api/apply", {"urls": [WORKDAY, SECOND, SF, ICIMS]})
    assert len(out["queued"]) == 4 and "password_problem" not in out, out
    made = [str(config.get_secret(n)) for n in ("workday_password", "successfactors_password")]
    assert all(made) and made[0] != made[1]
    assert config.get_secret("icims_password") == "typed-by-the-person"
    assert sorted(desk.made_passwords) == ["successfactors_password", "workday_password"]
    assert not any(p in caplog.text or p in str(desk.state()) for p in made)


def test_apply_makes_none_the_environment_gives(srv, accounts, monkeypatch):
    monkeypatch.setenv("JOB_APPLY_SECRET_WORKDAY_PASSWORD", "from-the-environment")
    desk = _desk(srv)
    run(desk.ready_passwords([WORKDAY, SF], []))
    assert config.get_secret("workday_password") == "from-the-environment"
    assert sorted(desk.made_passwords) == ["successfactors_password"]


@pytest.mark.parametrize("why", ["off", "practice", "never_submit", "consents", "first_run", "unloaded"])
def test_apply_makes_no_password_where_it_may_not(srv, accounts, monkeypatch, why):
    if why == "off":
        profile_with(accounts, "settings.manage_accounts", False)
    elif why == "practice":
        profile_with(accounts, "settings.submit_mode", "dry_run")
    elif why == "never_submit":
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    elif why == "first_run":
        profile_with(accounts, "personal.first_name", None)
        profile_with(accounts, "personal.email", None)
    desk = _desk(srv)
    if why == "consents":
        desk.setup_left = [7]
    elif why == "unloaded":  # (desk.json not read since the start: the switches are only defaults)
        desk._settings_unloaded = True
    assert desk._could_make_passwords() is False  # (what the page offers by, too)
    if why == "unloaded":  # (Apply reads the file again first, so only the offer goes by the defaults)
        return
    assert run(desk.ready_passwords([WORKDAY], [])) == ""
    assert not config.get_secret("workday_password") and not desk.made_passwords


@pytest.mark.parametrize("url", ["ftp://acme.wd1.myworkdayjobs.com/x/job/1", "https://www.indeed.com/viewjob?jk=1a2b",
                                 WORKDAY])
def test_no_password_for_an_opening_apply_would_not_queue(srv, accounts, url):
    desk = _desk(srv)
    desk.listings = [{**_rows()[0], "url": url}]
    if url == WORKDAY:
        desk.not_interested(url)
    assert run(desk.ready_passwords([url], [])) == ""
    assert not config.get_secret("workday_password") and not desk.made_passwords


def test_a_saved_job_and_one_apply_wont_queue(srv, accounts):
    desk = _desk(srv)
    t = srv.tracker()
    job, _ = t.upsert({"url": "https://gamma.wd1.myworkdayjobs.com/x/job/9", "title": "Tech", "company": "Gamma",
                       "ats": "workday"})
    gone, _ = t.upsert({"url": SF, "title": "Tech", "company": "Delta", "ats": "successfactors"})
    t.update(gone["id"], status="applied")
    run(desk.ready_passwords([SF], [job["id"], gone["id"]]))
    assert sorted(desk.made_passwords) == ["workday_password"]


def test_with_the_vault_not_answering_the_jobs_are_queued_and_the_page_is_told_why(srv, accounts, memory_vault,
                                                                                  monkeypatch):
    def locked(*a):
        raise RuntimeError("locked")

    monkeypatch.setattr(memory_vault, "get_password", locked)
    vault.status()
    desk = _desk(srv)
    out = _post(desk, "/api/apply", {"urls": [WORKDAY]})
    assert len(out["queued"]) == 1, out
    assert "couldn't make a password" in out["password_problem"] and "vault" in out["password_problem"], out
    assert not desk.made_passwords and "workday_password" not in (
        config.secrets_path().read_text(encoding="utf-8") if config.secrets_path().exists() else "")
    assert any(x.startswith("Workday: no password saved") for x in desk.preflight([WORKDAY]))


def test_the_line_before_apply_leaves_out_what_apply_makes(srv, accounts):
    desk = _desk(srv)
    assert not any("no password saved" in x for x in desk.preflight([WORKDAY, SF]))
    profile_with(accounts, "settings.manage_accounts", False)
    assert sum("no password saved" in x for x in desk.preflight([WORKDAY, SF])) == 2


def test_autopilot_makes_them_too_before_it_queues(srv, accounts, monkeypatch):
    wanted(accounts)
    desk = Desk(srv)
    desk.applier.start = lambda: None
    clock = Clock(NOON)
    desk.autopilot.now = clock
    desk.autopilot.on = True
    desk.autopilot.sync()
    desk.listings = [{**listing(1, "Acme Fab"), "url": WORKDAY, "ats": "workday"}]
    desk.search["at"] = NOON

    async def no_search(auto: bool = False) -> None:
        desk.search.update(status="done", at=clock.at)

    monkeypatch.setattr(desk, "find_jobs", no_search)
    seen = []
    apply = desk.apply
    monkeypatch.setattr(desk, "apply", lambda *a, **kw: (seen.append(bool(config.get_secret("workday_password"))),
                                                         apply(*a, **kw))[1])
    run(desk.autopilot.tick())
    assert seen == [True], (seen, desk.autopilot.record())
    assert yaml.safe_load((accounts / "profile.yaml").read_text(encoding="utf-8"))["settings"]["manage_accounts"]


def test_autopilot_asks_a_vault_that_wont_answer_once_a_pass_and_says_so(srv, accounts, memory_vault, monkeypatch):
    wanted(accounts)

    def locked(*a):
        raise RuntimeError("locked")

    monkeypatch.setattr(memory_vault, "get_password", locked)
    vault.status()
    desk = Desk(srv)
    desk.applier.start = lambda: None
    clock = Clock(NOON)
    desk.autopilot.now = clock
    desk.autopilot.on = True
    desk.autopilot.sync()
    desk.listings = [{**listing(1, "Acme Fab"), "url": WORKDAY, "ats": "workday"},
                     {**listing(2, "Beta Fab"), "url": SF, "ats": "successfactors"}]
    desk.search["at"] = NOON

    async def no_search(auto: bool = False) -> None:
        desk.search.update(status="done", at=clock.at)

    monkeypatch.setattr(desk, "find_jobs", no_search)
    asked, make_for = [], desk._make_for

    async def counted(names, made, replace=False, **how):
        asked.append(names)
        await make_for(names, made, replace, **how)

    monkeypatch.setattr(desk, "_make_for", counted)
    run(desk.autopilot.tick())
    said = desk.autopilot.record()["said"]
    assert len(desk.applier.runs) == 2 and len(asked) == 1, (len(desk.applier.runs), asked)
    assert said.startswith("Autopilot picked 2 openings. The desk couldn't make a password."), said


# ------------------------------------------------------------------ nobody is made a password before they were told
def test_nobody_is_made_a_password_before_they_were_told(srv, accounts):
    _desk_json(accounts)  # (set up before: Make my accounts on, never asked about passwords)
    desk = _desk(srv)
    assert run(desk.ready_passwords([WORKDAY], [])) == ""
    assert not config.get_secret("workday_password") and not desk.made_passwords
    assert any(x.startswith("Workday: no password saved") for x in desk.preflight([WORKDAY]))
    assert desk.state()["settings"]["password_offer"] is True
    out = _post(desk, "/api/settings", {"makes_passwords": True})
    assert out["makes_passwords"] is True and desk.state()["settings"]["password_offer"] is False
    run(_desk(srv).ready_passwords([WORKDAY], []))  # (kept in desk.json: a restart knows)
    assert config.get_secret("workday_password")


@pytest.mark.parametrize("now", ['{"makes_passwords": false}', '{"makes_passwords": "yes"}', "{not json"])
def test_the_yes_is_read_again_from_the_file_and_a_damaged_one_is_no(srv, accounts, now):
    desk = _desk(srv)
    assert desk.makes_passwords is True
    (accounts / "desk.json").write_text(now, encoding="utf-8")  # (another open desk, or a power cut)
    if now == '{"makes_passwords": "yes"}':
        desk = _desk(srv)
    run(desk.ready_passwords([WORKDAY], []))
    assert not config.get_secret("workday_password"), desk.makes_passwords


def test_a_yes_given_on_another_open_desk_is_taken_up(srv, accounts):
    _desk_json(accounts)
    desk = _desk(srv)
    _desk_json(accounts, makes_passwords=True)
    run(desk.ready_passwords([WORKDAY], []))
    assert config.get_secret("workday_password")


def test_the_yes_takes_only_true_or_false_and_no_tool_of_claudes_names_it(srv, accounts):
    _desk_json(accounts)
    desk = _desk(srv)
    assert "error" in _post(desk, "/api/settings", {"makes_passwords": "yes"})
    assert desk.makes_passwords is None
    src = config.PLUGIN_ROOT / "server" / "src" / "job_apply"
    naming = sorted(p.name for p in src.rglob("*.py") if "makes_passwords" in p.read_text(encoding="utf-8"))
    assert naming == ["desk.py"]


OFFERED = "#notices .offer"


def _never_asked(job_apply_home, **profile):
    profile_with(job_apply_home, "settings.manage_accounts", True)
    for key, value in profile.items():
        profile_with(job_apply_home, key, value)


def _page(srv, body):
    desk = _desk(srv)
    desk.standalone = True

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "home")
                await page.wait_for_function("state && state.settings")
                return await body(page, desk)
        finally:
            await desk.stop()

    return run(go())


@needs_browser
def test_someone_set_up_before_is_asked_once_and_make_them_is_a_yes(srv, job_apply_home):
    _never_asked(job_apply_home)

    async def body(page, desk):
        await page.wait_for_selector(OFFERED)
        said = await page.inner_text("#notices")
        await page.click(f"{OFFERED} [data-act=pw-offer-yes]")
        await page.wait_for_selector(OFFERED, state="detached")
        await page.wait_for_function("state.settings.makes_passwords")
        return said, desk.makes_passwords, await page.inner_text("#notices")

    said, mark, after = _page(srv, body)
    assert "make a strong password for each job system" in said and "resets it by email" in said, said
    assert "Make them for me" in said and "Not now" in said and "now handles" not in said, said
    assert mark is True and "now handles" not in after, after
    assert config.Profile.load().settings.manage_accounts_chosen


@needs_browser
def test_not_now_ends_the_notice_and_settings_keeps_the_way_to_turn_it_on(srv, job_apply_home):
    _never_asked(job_apply_home)

    async def body(page, desk):
        await page.click(f"{OFFERED} [data-act=pw-offer-no]")
        await page.wait_for_selector(OFFERED, state="detached")
        await page.reload()
        await page.wait_for_function("state && state.settings")
        gone = await page.locator(OFFERED).count()
        no = desk.makes_passwords
        await page.evaluate("location.hash = '#settings/passwords'")
        await page.wait_for_selector("#pw-offer:visible")
        line = await page.inner_text("#pw-offer")
        await page.click("#pw-offer [data-act=pw-offer-yes]")
        await page.wait_for_selector("#pw-offer", state="hidden")
        return gone, no, line, desk.makes_passwords

    gone, no, line, mark = _page(srv, body)
    assert (gone, no, mark) == (0, False, True) and "until you say so" in line, (gone, no, line, mark)


@needs_browser
def test_make_my_accounts_switched_on_in_settings_is_a_yes(srv, job_apply_home):
    profile_with(job_apply_home, "settings.manage_accounts", False)

    async def body(page, desk):
        await page.evaluate("location.hash = '#settings/applying'")
        assert await page.locator(OFFERED).count() == 0
        await page.check("#set-accounts")
        await page.wait_for_function("state.settings.makes_passwords")
        return desk.makes_passwords, await page.text_content("#set-accounts-said")

    mark, said = _page(srv, body)
    assert mark is True and "makes a strong password" in said, said


@needs_browser
def test_the_old_notices_button_is_no_yes_to_the_passwords(srv, job_apply_home):
    profile_with(job_apply_home, "settings.manage_accounts", None)
    _desk_json(job_apply_home, makes_passwords=False)

    async def body(page, desk):
        await page.click("#notices [data-act=accounts-keep]")
        await page.wait_for_function("state.settings.manage_accounts_chosen")
        return desk.makes_passwords

    assert _page(srv, body) is False


@needs_browser
def test_the_question_never_stands_over_a_problems_line(srv, job_apply_home, monkeypatch):
    _never_asked(job_apply_home)

    async def body(page, desk):
        await page.wait_for_selector(OFFERED)
        desk.applier.mail_problem = "The desk can't read your email."
        await page.wait_for_selector(OFFERED, state="detached")
        return await page.inner_text("#notices")

    assert "can't read your email" in _page(srv, body)


# (each button's words: where they are drawn, and what a press at either end of them lands on)
ENDS = """(acts) => [...document.querySelectorAll('#notices .offer button')].map((b) => {
  const range = document.createRange(); range.selectNodeContents(b);
  const words = range.getBoundingClientRect(), box = b.getBoundingClientRect(), y = words.top + words.height / 2;
  return {act: b.dataset.act, inside: words.left >= box.left - 1 && words.right <= box.right + 1
            && words.top >= box.top - 1 && words.bottom <= box.bottom + 1,
          box: [box.left, box.right, box.top, box.bottom], ends: [[words.left + 2, y], [words.right - 2, y]],
          hit: [words.left + 2, words.right - 2]
            .map((x) => document.elementFromPoint(x, y)?.closest('button')?.dataset.act)};
})"""


@needs_browser
@pytest.mark.parametrize("width", [1280, 420, 360])
@pytest.mark.parametrize("look", ["light", "dark"])
def test_the_notices_buttons_hold_their_words_and_a_press_does_its_own_thing(srv, job_apply_home, width, look):
    _never_asked(job_apply_home)

    async def body(page, desk):
        await page.set_viewport_size({"width": width, "height": 900})
        await page.evaluate("(look) => setLook(look)", look)
        await page.wait_for_selector(OFFERED)
        yes, no = await page.evaluate(ENDS)
        assert (yes["act"], no["act"]) == ("pw-offer-yes", "pw-offer-no")
        for b in (yes, no):
            assert b["inside"] and b["hit"] == [b["act"]] * 2, (width, b)
        (l1, r1, t1, b1), (l2, r2, t2, b2) = yes["box"], no["box"]
        assert r1 <= l2 or r2 <= l1 or b1 <= t2 or b2 <= t1, (yes["box"], no["box"])
        await page.mouse.click(*yes["ends"][1])  # (the last letters of "Make them for me")
        await page.wait_for_selector(OFFERED, state="detached")
        return desk.makes_passwords

    assert _page(srv, body) is True


def test_the_notice_says_all_that_the_setup_consent_says_and_when(srv):
    page = (config.PLUGIN_ROOT / "server" / "src" / "job_apply" / "static" / "desk.html").read_text(encoding="utf-8")
    consent = page[page.index('["manage_accounts", "Make my accounts on job sites",'):]
    consent = re.sub(r'"\s*\+\s*"', "", consent[:consent.index('["accept_notices"')])
    consent = " ".join(consent.split())
    notice = page[page.index("if (s.password_offer) notes.push("):]
    notice = " ".join(notice[:notice.index("else if")].split())
    agrees = ("in your name to each site's terms, and to being considered for other open positions where the site "
              "requires it, and nothing else.")
    assert f"agrees {agrees}" in consent and f"agreeing {agrees}" in notice, (consent, notice)
    assert "and your accounts with it" in notice and "save its password in Settings first, or the desk resets it by " \
        "email." in notice
    assert "As jobs are queued" in notice and "press Apply" not in notice
    for said in ('id="set-accounts-said">', 'id="pw-offer" hidden>'):  # (Settings: autopilot queues jobs too)
        line = page[page.index(said):].split("</p>")[0]
        assert "as jobs are queued" in line.lower() and "press Apply" not in line, line


@pytest.mark.parametrize("taken_back", ["switch", "not now"])
def test_a_yes_taken_back_while_one_is_made_stops_the_next(srv, accounts, monkeypatch, taken_back):
    desk = _desk(srv)
    make = config.make_site_password

    def made_then_off(name, replace=False):
        out = make(name, replace)
        if taken_back == "switch":
            config.set_setting("manage_accounts", False)
        else:
            _desk_json(accounts, makes_passwords=False)
        return out

    monkeypatch.setattr(config, "make_site_password", made_then_off)
    run(desk.ready_passwords([WORKDAY, SF], []))
    assert sorted(desk.made_passwords) == ["workday_password"] and not config.get_secret("successfactors_password")


def test_settings_own_make_asks_for_no_yes(srv, accounts):
    _desk_json(accounts)
    desk = _desk(srv)
    out = _post(desk, "/api/password/make", {"name": "workday_password"})
    assert config.get_secret("workday_password"), out


@needs_browser
def test_after_not_now_the_older_accounts_notice_waits_for_another_visit(srv, job_apply_home):
    _never_asked(job_apply_home)
    profile_with(job_apply_home, "settings.manage_accounts", None)

    async def body(page, desk):
        await page.click(f"{OFFERED} [data-act=pw-offer-no]")
        await page.wait_for_selector(OFFERED, state="detached")
        await page.wait_for_function("!state.settings.password_offer")
        now = await page.inner_text("#notices")
        focus = await page.evaluate(FOCUSED)
        await page.reload()
        await page.wait_for_selector("#notices [data-act=accounts-keep]")
        return now, focus

    now, focus = _page(srv, body)
    assert "now handles" not in now and focus == "page-title", (now, focus)


@needs_browser
def test_after_make_them_the_keyboard_goes_to_the_pages_heading(srv, job_apply_home):
    _never_asked(job_apply_home)

    async def body(page, desk):
        await page.focus(f"{OFFERED} [data-act=pw-offer-yes]")
        await page.keyboard.press("Enter")
        await page.wait_for_selector(OFFERED, state="detached")
        await page.wait_for_function(f"({FOCUSED!r}, document.activeElement.id === 'page-title')")
        await page.evaluate("location.hash = '#settings/passwords'")
        desk.makes_passwords = None
        desk._save_settings_quietly()
        await page.click("#pw-offer [data-act=pw-offer-yes]")
        await page.wait_for_function("document.activeElement.id === 'panel-passwords-h'")

    _page(srv, body)


@needs_browser
@pytest.mark.parametrize("beside", [{"restored": "2 jobs are back in the queue."},
                                    {"never_reached": [{"job_id": 1, "title": "Tech", "company": "Acme",
                                                        "url": "https://example.com/1"}]},
                                    {"autopilot": {"sending": "stopped: three sends had no confirmation."}}],
                         ids=["restored", "never reached", "autopilot's red line"])
def test_the_question_stands_beside_no_other_question_and_over_no_red_line(srv, job_apply_home, beside):
    _never_asked(job_apply_home)
    if "autopilot" in beside:
        _desk_json(job_apply_home, autopilot=True)

    async def body(page, desk):
        real = desk.state

        def state(*a, **kw):
            out = real(*a, **kw)
            for key, value in beside.items():
                out[key] = {**out[key], **value} if key == "autopilot" else value
            return out

        desk.state = state
        await page.reload()
        await page.wait_for_function("state && state.settings.password_offer")
        await page.wait_for_timeout(200)
        return await page.locator(OFFERED).count()

    assert _page(srv, body) == 0


@needs_browser
def test_the_switch_and_the_profile_agree_when_the_yes_cant_be_saved(srv, job_apply_home):
    profile_with(job_apply_home, "settings.manage_accounts", False)

    async def body(page, desk):
        await page.evaluate("location.hash = '#settings/applying'")
        await page.route("**/api/settings", lambda route: route.abort())
        await page.click("#set-accounts")  # (put back as the save fails: check() would call that no change)
        await page.wait_for_selector(".set-err:visible")
        return await page.is_checked("#set-accounts")

    assert _page(srv, body) is False
    assert config.Profile.load().settings.manage_accounts is False


# ------------------------------------------------------------------ 4.3: an emailed code's card offers the app password
def _code_desk(srv, job_apply_home, mail="gmail.com", standalone=True, **shape):
    """`mail`: the service the made-up person's address is with (no whole address here: it could be somebody's)."""
    profile_with(job_apply_home, "personal.email", f"sam@{mail}")
    desk, jobs = _stopped_desk(srv, {"Example Code": {"status": "needs_you", "need": "email_code",
                                                      "code": "email_code", **shape}})
    desk.standalone = standalone
    return desk


def _on_cards(desk, body):
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#needs .task")
                return await body(page)
        finally:
            await desk.stop()

    return run(go())


OFFER = "#needs [data-act=mail-offer]"


@needs_browser
@pytest.mark.parametrize("mail, page_said", [("gmail.com", "myaccount.google.com/apppasswords"),
                                                ("yahoo.com", "login.yahoo.com/account/security"),
                                                ("icloud.com", "account.apple.com"),
                                                ("aol.com", "login.aol.com/account/security")])
def test_a_code_card_offers_three_steps_for_the_mail_service_and_saves_the_way_settings_does(
        srv, job_apply_home, mail, page_said, monkeypatch):
    tried = []
    monkeypatch.setattr(mailbox, "try_sign_in", lambda a, p, w: tried.append((a, p)) and None)
    desk = _code_desk(srv, job_apply_home, mail)

    async def body(page):
        await page.click(OFFER)
        steps = await page.locator("#mailset-steps li").all_inner_texts()
        held = await page.is_disabled("#mailset-test")
        await page.fill("#mailset-pw", "made-up-app-password")
        await page.click("#mailset-save")
        await page.wait_for_function("!document.querySelector('#mailset-test').disabled")
        left = await page.input_value("#mailset-pw")
        await page.click("#mailset-test")
        await page.wait_for_function("document.querySelector('#mailset-said').textContent.startsWith('It works')")
        await page.wait_for_function(f"!document.querySelector('{OFFER}')")
        open_ = await page.evaluate("document.querySelector('#mailset').open")
        return steps, held, left, open_, await page.evaluate("JSON.stringify(state)")

    steps, held, left, open_, state = _on_cards(desk, body)
    assert len(steps) == 3 and page_said in steps[0] and "Job Desk" in steps[1] and "Test it now" in steps[2], steps
    assert held and left == "" and open_
    assert config.get_secret("email_password") == "made-up-app-password"
    assert tried == [(f"sam@{mail}", "made-up-app-password")] and "made-up-app-password" not in state


# (the steps as each provider's own pages give them; AOL's couldn't be read, so no button of theirs is named)
@needs_browser
@pytest.mark.parametrize("mail, first, second", [
    ("gmail.com", ["2-Step Verification on first", "work or school account"], ["16 characters"]),
    ("yahoo.com", ["External connections", "Create app password", "Not every account"], ["Generate password"]),
    ("icloud.com", ["two-factor authentication on first", "Sign-In and Security", "App-Specific Passwords"],
     ["Generate an app-specific password"]),
    ("aol.com", ["app passwords under account security"], ["Make one"])])
def test_each_mail_services_steps_are_its_own_pages_and_say_what_is_needed_first(srv, job_apply_home, mail,
                                                                                first, second):
    async def body(page):
        await page.click(OFFER)
        return await page.locator("#mailset-steps li").all_inner_texts()

    steps = _on_cards(_code_desk(srv, job_apply_home, mail), body)
    assert len(steps) == 3 and all(w in steps[0] for w in first) and all(w in steps[1] for w in second), steps
    assert "Job Desk" in steps[1], steps
    assert mail != "aol.com" or not any("Generate" in x or "press Create" in x for x in steps), steps


FOCUSED = "document.activeElement.id || document.activeElement.dataset.act || document.activeElement.tagName"


def _slow(monkeypatch, seconds=1.0):
    save = config.save_site_password
    monkeypatch.setattr(config, "save_site_password", lambda n, v: (time.sleep(seconds), save(n, v))[1])
    monkeypatch.setattr(mailbox, "try_sign_in", lambda a, p, w: time.sleep(seconds))


@needs_browser
def test_a_slow_answer_leaves_the_keyboard_and_what_is_typed_alone(srv, job_apply_home, monkeypatch):
    _slow(monkeypatch)

    async def body(page):
        await page.click(OFFER)
        await page.fill("#mailset-pw", "first-made-up")
        await page.press("#mailset-pw", "Enter")
        await page.focus("#mailset [data-act=mailset-close]")
        await page.fill("#mailset-pw", "typed-meanwhile")  # (focus goes to the box with it)
        await page.focus("#mailset [data-act=mailset-close]")
        await page.wait_for_function("!document.querySelector('#mailset-test').disabled")
        after_save = (await page.evaluate(FOCUSED), await page.input_value("#mailset-pw"))
        await page.click("#mailset-test")
        await page.focus("#mailset-pw")
        await page.wait_for_function("document.querySelector('#mailset-said').textContent.startsWith('It works')")
        return after_save, await page.evaluate(FOCUSED)

    after_save, after_test = _on_cards(_code_desk(srv, job_apply_home), body)
    assert after_save == ("mailset-close", "typed-meanwhile") and after_test == "mailset-pw", (after_save, after_test)


@needs_browser
def test_a_closed_window_is_emptied_gives_the_keyboard_back_and_ignores_a_late_answer(srv, job_apply_home,
                                                                                    monkeypatch):
    _slow(monkeypatch)

    async def body(page):
        await page.focus(OFFER)
        await page.keyboard.press("Enter")
        await page.keyboard.type("half-typed")
        await page.keyboard.press("Escape")
        await page.wait_for_function("document.querySelector('#mailset-pw').value === ''")  # (at the close event)
        closed = (await page.input_value("#mailset-pw"), await page.evaluate(FOCUSED))
        await page.click(OFFER)
        await page.fill("#mailset-pw", "made-up-password")
        await page.press("#mailset-pw", "Enter")
        await page.keyboard.press("Escape")
        await page.click(OFFER)
        await page.keyboard.type("third")
        await page.wait_for_timeout(1600)  # (the first opening's answer comes now)
        return closed, await page.input_value("#mailset-pw"), await page.inner_text("#mailset-said")

    closed, box, said = _on_cards(_code_desk(srv, job_apply_home), body)
    assert closed == ("", "mail-offer") and box == "third" and said == "", (closed, box, said)


@needs_browser
def test_a_password_half_typed_outlasts_the_card_drawn_again(srv, job_apply_home):
    desk = _code_desk(srv, job_apply_home)

    async def body(page):
        await page.click(OFFER)
        await page.keyboard.type("half")
        next(iter(desk.applier.runs.values())).reason = "Waiting still."
        await page.wait_for_function("document.querySelector('#needs').textContent.includes('Waiting still.')")
        await page.keyboard.type("-typed")
        return await page.input_value("#mailset-pw")

    assert _on_cards(desk, body) == "half-typed"


@needs_browser
@pytest.mark.parametrize("mail, said", [("outlook.com", "Outlook, Hotmail or Live"),
                                           ("hotmail.co.uk", "Outlook, Hotmail or Live"),
                                           ("example.com", "Gmail, Yahoo, iCloud and AOL")])
def test_an_address_the_desk_cant_read_is_told_plainly(srv, job_apply_home, mail, said):
    desk = _code_desk(srv, job_apply_home, mail)

    async def body(page):
        return await page.locator("#needs [data-mail-cant]").inner_text(), await page.locator(OFFER).count()

    text, offers = _on_cards(desk, body)
    assert said in text and offers == 0, text


@needs_browser
@pytest.mark.parametrize("why", ["inside Claude", "saved", "texted", "a sign-in"])
def test_the_offer_is_left_out_where_it_cant_or_neednt_help(srv, job_apply_home, why):
    desk = _code_desk(srv, job_apply_home, standalone=why != "inside Claude",
                      **({"mail_texted": True} if why == "texted" else {}),
                      **({"need": "sign_in", "code": "sign_in"} if why == "a sign-in" else {}))
    if why == "saved":
        config.save_site_password("email_password", "made-up")

    async def body(page):
        return await page.locator("#needs [data-act=mail-offer], #needs [data-mail-cant]").count()

    assert _on_cards(desk, body) == 0


@needs_browser
@pytest.mark.parametrize("fault, offered", [("The desk couldn't look in your inbox just now.", 0), ("refused", 1)])
def test_with_a_password_saved_only_a_refused_one_is_offered_again_and_it_can_be_tested(srv, job_apply_home, fault,
                                                                                       offered):
    config.save_site_password("email_password", "made-up")
    desk = _code_desk(srv, job_apply_home)
    desk.applier.mail_problem = fault
    if offered:
        desk.applier._mail_refused = "made-up"

    async def body(page):
        n = await page.locator(OFFER).count()
        if n:
            await page.click(OFFER)
        return n, n and await page.is_enabled("#mailset-test")

    assert _on_cards(desk, body) == (offered, bool(offered) if offered else 0)


# ------------------------------------------------------------------ left from 0.4.97's last page review
async def _press_until_done(page):
    """Save pressed (a change made elsewhere is refused or asked about once), and what it said each time."""
    said = []
    for _ in range(3):
        await _next(page)
        if not await page.evaluate("document.querySelector('#setup').open"):
            break
        said.append(await page.inner_text("#setup-error"))
    await _closed(page)
    return said


@needs_browser
@pytest.mark.parametrize("elsewhere", [{"us_citizen": False}, {"authorized_to_work": False}])
def test_not_allowed_leaves_no_yes_and_no_us_citizenship_behind(srv, job_apply_home, elsewhere):
    """Picked here over a saved citizen while something else was written: saved as not allowed alone."""
    _own_profile()
    _write(_right(**CITIZEN))

    async def body(page, desk):
        await _go(page, 4)
        await page.check("[data-sf-right][value=none]")
        _write(lambda data: data["work_authorization"].update(elsewhere))
        await _press_until_done(page)

    _open_by_hand(srv, body)
    assert _saved_right() == {"authorized_to_work": False}


@needs_browser
def test_a_citizenship_changed_alone_elsewhere_is_kept_beside_a_pick_that_isnt_citizen(srv, job_apply_home):
    _own_profile()
    _write(_right(**CITIZEN))

    async def body(page, desk):
        await _go(page, 4)
        await page.check("[data-sf-right][value=visa]")
        await page.check("[data-sf-auth=requires_sponsorship][value=yes]")
        _write(lambda data: data["work_authorization"].update(citizenship="Mexico"))
        return await _press_until_done(page)

    said = _open_by_hand(srv, body)
    assert not any("right to work" in x for x in said), said
    assert _saved_right() == {**VISA, "citizenship": "Mexico"}


@needs_browser
def test_a_town_changed_on_its_own_says_the_street_and_zip_stay(srv, job_apply_home):
    _own_profile()
    _write(lambda data: data["personal"]["address"].update(line1="12 Example Street", postal_code="89002"))

    async def body(page, desk):
        await _go(page, 3)
        before = await page.inner_text("#setup-address")
        await page.fill("#setup-town", "Reno, NV")
        said = await page.inner_text("#setup-address")
        await page.fill("#setup-town", "Reno, NV 89501")
        with_zip = await page.inner_text("#setup-address")
        await page.fill("#setup-town", "henderson, nv")  # (only its capitals: the same town)
        return before, said, with_zip, await page.inner_text("#setup-address")

    before, said, with_zip, back = _open_by_hand(srv, body)
    assert before == back == "", (before, back)
    assert "12 Example Street" in said and "89002" in said and "About you" in said, said
    assert "12 Example Street" in with_zip and "89002" not in with_zip, with_zip


@needs_browser
def test_a_slow_yes_never_takes_the_keyboard_from_a_box_being_typed_in(srv, job_apply_home):
    _never_asked(job_apply_home)

    async def body(page, desk):
        go = asyncio.Event()

        async def slow(route):
            await go.wait()
            await route.continue_()

        await page.route("**/api/settings", slow)
        await page.click(f"{OFFERED} [data-act=pw-offer-no]")
        await page.evaluate("location.hash = '#openings'")
        await page.locator("input[type=search]:visible").first.click()
        await page.keyboard.type("cash")
        go.set()
        await page.wait_for_function("pwAnswered && !busy && state.settings.makes_passwords === false")
        await page.wait_for_timeout(100)
        await page.keyboard.type("ier")
        return await page.evaluate("document.activeElement.value")

    assert _page(srv, body) == "cashier"

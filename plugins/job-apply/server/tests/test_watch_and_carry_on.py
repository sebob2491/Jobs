"""B2: after the person's own act in the desk's browser window (a cookie banner, a notice or agreement that is theirs,
an assessment, a greyed step button, ...), the desk carries on by itself once its tab shows that one thing done
(pipeline.WATCHED_STOPS, _obstacle_gone, Applier._watch, _watched_past, _pick_up_left). It only reads the tab: it
never presses, types or agrees to anything to make the obstacle go, never watches for a Submit, never carries on from
a page that looks sent, and never fights the desk's own timed tries after a site's error."""

import asyncio
import copy
import time
from pathlib import Path

import pytest
import yaml
from conftest import browser_available, fixture_url, run

import job_apply.pipeline as pipeline
from job_apply import config, learned
from job_apply.pipeline import (CARRY_ON_SETTLE, NEVER_WATCHED, SITE_ERRORS, STOP_CODES, WATCHED_BY_NEED,
                                WATCHED_STOPS, Applier, Run, _obstacle_gone)
from test_desk_home import _canned_desk, _on_canned_page, _state
from test_learned import MOVED, PLACE, WORDS, _hand
from test_pipeline import state, until

needs_browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

URL = "https://acme.example/careers/apply"
CARRY = "so the desk carried on by itself"


# ------------------------------------------------------------------------------- the lists, and each condition
def test_every_stop_code_is_watched_or_never_and_says_why():
    assert WATCHED_STOPS.isdisjoint(WATCHED_BY_NEED) and WATCHED_STOPS.isdisjoint(NEVER_WATCHED)
    assert WATCHED_BY_NEED.isdisjoint(NEVER_WATCHED)
    assert WATCHED_STOPS | WATCHED_BY_NEED | NEVER_WATCHED == STOP_CODES  # (a new code must be placed in one)
    assert WATCHED_STOPS <= STOP_CODES and WATCHED_BY_NEED <= STOP_CODES
    sends = {"your_submit", "submit_not_allowed", "account_as_you_apply", "review_errors", "not_submitted",
             "submit_failed", "check_submit", "captcha"}
    assert not WATCHED_STOPS & sends  # (never a Submit's, nor the review page's CAPTCHA)
    assert not WATCHED_STOPS & SITE_ERRORS  # (the site's own trouble: the desk's own timed tries, B3)
    assert not WATCHED_STOPS & {"site_blocks", "site_unreachable", "practice_stop", "questions", "restarted"}


PAGE = {"url": URL, "headings": ["Your experience"],
        "fields": [{"id": "y", "label": "Years of experience", "kind": "text"}], "actions": []}
THANKS = {"url": URL + "/done", "headings": ["Thank you"], "fields": [], "actions": []}
GREYED = [{"id": "n", "text": "Next", "disabled": True}]
ON = [{"id": "n", "text": "Next"}]
DIALOG = {"heading": "AI notice", "buttons": [{"id": "a", "text": "I Agree"}, {"id": "c", "text": "Cancel"}]}
REVIEW = {"url": URL + "/review", "headings": ["Review your application"], "fields": [],
          "actions": [{"id": "s", "text": "Submit application", "is_submit": True}], "dialogs": []}
SEARCH = {"url": "https://acme.example/careers/search?q=engineer", "headings": ["Search jobs"],
          "fields": [{"id": "k", "label": "Keywords", "kind": "search"}],
          "actions": [{"id": "j", "text": "Field Engineer"}], "dialogs": []}
MID_ASSESSMENT = {"url": URL + "/assessment/q3", "headings": ["Question 3 of 20"],
                  "fields": [{"id": "q", "label": "I prefer to work alone", "kind": "radio",
                              "options": ["Agree", "Disagree"]}],
                  "actions": [{"id": "n", "text": "Next"}], "dialogs": []}
# a further step of the application at another address (its next page: boxes to fill and a Next)
FURTHER = {**MOVED, "url": URL + "/step-2"}


def page(**more):
    return {**copy.deepcopy(PAGE), **more}


def watch_of(code, at=None, **marks):
    return {"code": code, "sig": pipeline._page_sig(at or PAGE), "at": URL, **marks}


# (the stop's code and its marks, a page where what it waits on is gone (and its text), a page where it isn't)
CASES = {
    "cookie": (("cookie_banner", {"buttons": ["Agree and Proceed"]}),
               page(actions=[]), page(actions=[{"id": "b", "text": "Agree and Proceed", "cookie": True}]),
               page(dialogs=[{"heading": "Cookies", "cookie": True, "buttons": []}])),
    "cookie_link_stays": (("cookie_banner", {"buttons": ["Agree and Proceed", "Cookie Settings"]}),
                          page(actions=[{"id": "f", "text": "Cookie Settings", "cookie": True}]),
                          page(actions=[{"id": "b", "text": "Agree and Proceed", "cookie": True},
                                        {"id": "f", "text": "Cookie Settings", "cookie": True}]),
                          # (its preferences opened in place: the banner's other choices, not answered yet)
                          page(actions=[{"id": "c", "text": "Confirm My Choices", "cookie": True}])),
    "cookie_floating_button": (("cookie_banner", {"buttons": ["Agree and Proceed"]}),
                               page(actions=[{"id": "o", "text": "", "cookie": True}]), None,
                               page(url="https://acme.example/careers", actions=[])),
    "notice": (("notice_theirs", {"heading": "AI notice"}),
               page(dialogs=[]), page(dialogs=[DIALOG]), page(dialogs=[{**DIALOG, "heading": "AI notice"}])),
    "notice_other_one": (("notice_theirs", {"heading": "AI notice"}),
                         page(dialogs=[{**DIALOG, "heading": "A different one"}]), page(dialogs=[DIALOG]),
                         SEARCH),
    "greyed_on": (("button_greyed", {"before": {"actions": GREYED}}),
                  page(actions=ON), page(actions=GREYED), None),
    "greyed_on_with_an_error": (("button_greyed", {"before": {"actions": GREYED}}),
                                None, page(actions=ON, errors=["This field is required"]), None),
    "greyed_moved": (("button_greyed", {"before": {"actions": GREYED}}),
                     MOVED, page(actions=GREYED), {**page(actions=ON, fields=[]), "url": URL + "/elsewhere"}),
    "greyed_agreement": (("button_greyed", {"button": "I Accept"}),
                         page(headings=["Next page"], actions=[]),
                         page(actions=[{"id": "x", "text": "I Accept", "disabled": True}]), None),
    "no_step_button": (("no_step_button", {}), MOVED, page(), SEARCH),
    "step_not_saved": (("step_not_saved", {}), FURTHER, page(errors=["Fix this"]), None),
    "agreement_theirs": (("agreement_theirs", {"button": "I Accept"}),
                         page(headings=["Next"], actions=ON), page(headings=["Next"], actions=[
                             {"id": "x", "text": "I Accept"}]), page(actions=ON)),
    "sends_first": (("sends_first", {"button": "Send my details"}),
                    page(headings=["Next"], actions=ON),
                    page(headings=["Next"], actions=[{"id": "x", "text": "Send my details"}]), page(actions=ON)),
    "agreement_stayed_button": (("agreement_stayed", {"button": "I Agree"}),
                                page(headings=["Next"], actions=[]), page(actions=[{"id": "x", "text": "I Agree"}]),
                                None),
    "agreement_stayed_dialog": (("agreement_stayed", {"heading": "Profile"}),
                                page(dialogs=[]), page(dialogs=[{"heading": "Profile", "buttons": []}]), None),
    "assessment": (("assessment", {}),
                   page(actions=[]), page(actions=[{"id": "t", "text": "Take Assessment"}]), MID_ASSESSMENT),
    "assessment_elsewhere_further": (("assessment", {}),
                                     None, page(actions=[{"id": "t", "text": "Take Assessment"}]), FURTHER),
    "screening": (("screening", {}),
                  page(headings=["Next"], actions=[]),
                  page(headings=["Next"], actions=[{"id": "s", "text": "Complete Tax Credit Screening"}]),
                  page(errors=["Complete the following section: Employment Tax Credit Screening"])),
    "screening_elsewhere": (("screening", {}),
                            None,
                            page(headings=["Next"], actions=[{"id": "s", "text": "Complete Tax Credit Screening"}]),
                            FURTHER),
}
# each kind of stop (the step's own), gone on a further step of the application at another address
for _code, _marks in (("cookie_banner", {"buttons": ["Agree and Proceed"]}),
                      ("notice_theirs", {"heading": "AI notice"}),
                      ("agreement_theirs", {"button": "I Accept"}), ("sends_first", {"button": "Send my details"}),
                      ("agreement_stayed", {"button": "I Agree"}), ("button_greyed", {"before": {"actions": GREYED}})):
    CASES[f"{_code}_further"] = ((_code, _marks), FURTHER, None, SEARCH)


@pytest.mark.parametrize("name", list(CASES))
def test_obstacle_gone_reads_each_condition(name):
    (code, marks), gone, still, also_still = CASES[name]
    # (the stop's own page: what the person was shown)
    at = {"cookie": still, "notice": still, "assessment": still}.get(name, page())
    watch = watch_of(code, at, **marks)
    if gone is not None:
        assert _obstacle_gone(watch, gone, "") is True, name
    if still is not None:
        assert _obstacle_gone(watch, still, "") is False, name
    if also_still is not None:
        assert _obstacle_gone(watch, also_still, "") is False, name


def test_a_page_that_thanks_the_person_is_never_the_step_gone_on_to():
    for code in ("no_step_button", "step_not_saved"):
        watch = watch_of(code)
        assert _obstacle_gone(watch, MOVED, "") is True
        assert _obstacle_gone(watch, {**MOVED, "headings": ["References"]}, "Thank you for applying!") is False
        assert _obstacle_gone(watch, page(), "") is False  # (the page as it was: nothing moved)
        assert _obstacle_gone(watch, THANKS, "") is False  # (no further step of an application)


# -------------------------------------------------------------------------- the desk's side, with a fake browser
class FakeBrowser:
    """Only what a watch may use: it reads the tab (peek) and asks whether it is lost. Anything else it is asked
    (a click, a fill, a press) raises, so a watch that pressed anything to make its obstacle go fails here."""

    def __init__(self, data, text=""):
        self.data, self.text, self.looks = data, text, 0
        self.then = None  # (what the next look does besides: an update's hold set meanwhile, say)

    async def peek(self, tab):
        self.looks += 1
        if self.then is not None:
            self.then()
        src = tab.fake if isinstance(tab, FakeTab) else self  # (each job's own tab)
        return copy.deepcopy(src.data), src.text

    def lost(self, tab):
        return ""

    unmarked = 0

    def marked(self, tab):  # (no tab here is listened to for the person's changes)
        return False

    async def unmark(self, tab):  # (a tab no longer listened to for the person's own changes: A4)
        FakeBrowser.unmarked += 1


class FakeTab:
    """The job's tab, as far as the desk asks without the browser: where it is, and that it's open."""

    def __init__(self, fake):
        self.fake, self.brought = fake, 0

    @property
    def url(self):
        return self.fake.data.get("url") or ""

    def is_closed(self):
        return False

    async def bring_to_front(self):
        self.brought += 1


class Stub:  # (the server, its browser looked through)
    def __init__(self, srv, browser):
        self._srv, self.browser = srv, browser

    def __getattr__(self, name):
        return getattr(self._srv, name)


def stopped_at(srv, monkeypatch, code, shown, **marks):
    """An applier with a job stopped at `code` on the page `shown` (the person's tab, read through a fake browser)."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0)  # (two looks "a poll apart" are two looks)
    job = srv.add_job(url=URL, title="Technician", company="Acme")["job"]
    applier = Applier(srv)
    r = Run(job["id"], "Technician", "Acme", status="running", url=URL)
    fake = FakeBrowser(shown)
    r.page = FakeTab(fake)
    applier.runs[job["id"]] = r
    applier.srv = Stub(srv, fake)
    applier._pause(r, "stuck", "Over to you. Do it, then press Carry on.", code=code)
    applier._watch(r, shown, **marks)
    return applier, r, fake


def again(applier, r, shown, **marks):
    """The pass after a carry on by itself stopping again: the same stop, on the page `shown`."""
    r.status = "running"
    applier._cancel(r.job_id)  # (its task taken by the worker)
    applier._pause(r, "stuck", "Over to you. Do it, then press Carry on.", code=r.code)
    return applier._watch(r, shown, **marks)


def looks(applier, n=3):
    for _ in range(n):
        run(applier._pick_up_left())


COOKIE_PAGE = page(actions=[{"id": "b", "text": "Agree and Proceed", "cookie": True}])


def test_a_watch_is_set_only_where_the_stop_is_watched_and_its_obstacle_is_there_to_see(srv, monkeypatch):
    applier, r, _ = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    assert r.watch_for == {"code": "cookie_banner", "sig": pipeline._page_sig(COOKIE_PAGE), "at": URL,
                           "buttons": ["Agree and Proceed"], "said": pipeline._BY_ITSELF}
    assert r.left and not r.blocking and r.public()["watching"] is True
    assert "watch_for" not in r.public() and "carried" not in r.public()
    # (a stop that is never watched; or a site's passing error, which the desk's own tries are for)
    for code in ("questions", "practice_stop", "your_submit", "site_error", "try_later", "review_errors"):
        applier, r, _ = stopped_at(srv, monkeypatch, code, COOKIE_PAGE)
        assert r.watch_for is None and not r.left and r.public()["watching"] is False, code
    # (an obstacle the tab never showed: nothing tells the person's act from none)
    applier, r, _ = stopped_at(srv, monkeypatch, "cookie_banner", page())
    assert r.watch_for is None and not r.left
    # (a closed or lost tab)
    applier, r, _ = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    r.watch_for, r.left = None, False
    r.page = None
    assert applier._watch(r, COOKIE_PAGE) is False and r.watch_for is None


# ------------------------------------------------------------------------------------------- the card's words
STEP_SAYS = "If you go on to a next step with boxes to fill there, the desk carries on by itself."


def test_a_watched_card_says_carry_on_and_carrying_on_by_itself_both(srv, monkeypatch):
    """The review of B2 (3): a watched card says to press Carry on, then that the desk also carries on by itself;
    a step's says so only for a next step with boxes to fill (never the review page: it won't go on onto a Submit)."""
    applier, r, _ = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    assert r.reason == "Over to you. Do it, then press Carry on." + pipeline._BY_ITSELF
    assert pipeline._BY_ITSELF == (" The desk also carries on by itself once it sees that done, on the page it stopped"
                                   " on or the next step.")
    # (an assessment or screening is read done on the page it stopped on alone: its card says no more than that)
    for code in ("assessment", "screening"):
        applier, r, _ = stopped_at(srv, monkeypatch, code, page(actions=[{"id": "t", "text": "Take Assessment"}]))
        assert r.reason == "Over to you. Do it, then press Carry on." + pipeline._BY_ITSELF_HERE, (code, r.reason)
    assert pipeline._BY_ITSELF_HERE == (" The desk also carries on by itself once it sees that done on the page it"
                                        " stopped on.")
    for code in ("no_step_button", "step_not_saved"):
        applier, r, _ = stopped_at(srv, monkeypatch, code, page())
        assert r.reason == f"Over to you. Do it, then press Carry on. {STEP_SAYS}", (code, r.reason)
    # (put after the sentence that says to press Carry on, before anything said after it)
    assert pipeline._after_carry_on("A. Do it, then press Carry on here. More.", " X.") == \
        "A. Do it, then press Carry on here. X. More."


@pytest.mark.parametrize("why", ["no_cookie_button", "a_submit", "a_greyed_submit", "tab_gone"])
def test_a_watch_declined_leaves_the_card_saying_to_press_carry_on(srv, monkeypatch, why):
    """The review of B2 (3): where the desk won't watch (nothing to see go, a page with a Submit, no tab), its card
    says only to press Carry on, as before B2, never that it carries on by itself."""
    shown = {"no_cookie_button": page(actions=[{"id": "a", "text": "Accept and continue"}]),
             "a_submit": {**COOKIE_PAGE, "actions": [*COOKIE_PAGE["actions"],
                                                     {"id": "s", "text": "Submit application", "is_submit": True}]},
             "a_greyed_submit": page(actions=[{"id": "s", "text": "Submit", "is_submit": True, "disabled": True}]),
             "tab_gone": COOKIE_PAGE}[why]
    code = "button_greyed" if why == "a_greyed_submit" else "cookie_banner"
    monkeypatch.setattr(FakeBrowser, "lost", lambda self, tab: "closed" if why == "tab_gone" else "")
    applier, r, _ = stopped_at(srv, monkeypatch, code, shown)
    assert applier._watch(r, shown) is False
    assert r.watch_for is None and not r.left and r.public()["watching"] is False
    assert r.reason == "Over to you. Do it, then press Carry on.", r.reason


def test_the_next_pause_or_a_carry_on_ends_a_watch(srv, monkeypatch):
    applier, r, _ = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    applier._pause(r, "stuck", "Over to you again.", code="no_way_in")
    assert r.watch_for is None
    applier, r, _ = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    applier.resume(r.job_id)
    assert r.watch_for is None and r.status == "queued" and not r.carried_held


def test_no_carry_on_while_the_person_is_still_at_work_in_the_tab(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = page()  # the person chose in the banner: it's gone
    r.active_at = time.time() - 2  # ...and worked in the tab 2 seconds ago
    assert run(applier._watched_past(r)) is False
    assert run(applier._watched_past(r)) is False  # (two looks, but the tab hasn't stood still long enough)
    r.active_at = time.time() - CARRY_ON_SETTLE - 1
    assert run(applier._watched_past(r)) is True
    assert CARRY_ON_SETTLE == 8


def test_it_is_two_looks_a_poll_apart_not_one(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 3)
    fake.data = page()
    r.active_at = time.time() - 60
    assert run(applier._watched_past(r)) is False  # (a page caught between two states is not the person's act)
    assert run(applier._watched_past(r)) is False  # (and a second look straight after isn't a poll later)
    r.moved_since -= 4
    assert run(applier._watched_past(r)) is True


def test_a_bot_check_drawn_on_a_watched_tab_holds_it(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = {"url": URL, "title": "Just a moment...", "fields": [], "actions": []}  # (obstacle gone, a check drawn)
    assert pipeline.classify(fake.data, "") == "bot_check"
    r.active_at = time.time() - 60
    for _ in range(3):
        assert run(applier._watched_past(r)) is False
    assert r.watch_for is not None and r.left  # (still watched: the check is the person's)
    run(applier._pick_up_left())
    assert r.status == "needs_you" and not applier.tasks  # (nothing queued, nothing solved)


def test_a_tab_still_loading_is_never_carried_on_from(srv, monkeypatch):
    """The review of B2 (8): the obstacle gone and the tab still a minute, but the page loading: not yet."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = {**page(), "loading": True}
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "needs_you" and r.watch_for is not None and not applier.tasks
    fake.data = page()  # (loaded)
    looks(applier)
    assert r.status == "queued"


def test_an_update_set_during_the_look_carries_nothing_on(srv, monkeypatch):
    """The review of B2 (8): an update's hold set while the tab was being looked at: nothing queued after it."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier, 1)  # (the first look: past it from the second, a poll on)
    fake.then = lambda: setattr(applier, "updating", True)
    run(applier._pick_up_left())
    assert r.status == "needs_you" and not applier.tasks and r.watch_for is not None


def test_an_update_set_during_the_look_at_a_bot_check_carries_nothing_on(srv, monkeypatch):
    """The review of B2 (8): the same for a stop watched by its need (a bot check solved in its tab)."""
    applier, r, fake = stopped_at(srv, monkeypatch, "questions", page())
    applier._pause(r, "bot_check", "Solve it in the desk's browser window.", code="bot_check")
    assert r.left
    fake.data = page()  # (solved: the form)
    looks(applier, 1)
    fake.then = lambda: setattr(applier, "updating", True)
    run(applier._pick_up_left())
    assert r.status == "needs_you" and not applier.tasks
    applier.updating, fake.then = False, None
    run(applier._pick_up_left())
    assert r.status == "queued"


def test_a_watch_for_another_stop_than_the_cards_ends(srv, monkeypatch):
    """The review of B2 (8): a card whose stop is now another (said again, say, as a try after a site's error does)
    than the one its tab was watched for is never carried on by the old watch, and its card's words lose the watch's."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = page()
    r.active_at = time.time() - 60
    r.code = "no_way_in"
    looks(applier)
    assert r.status == "needs_you" and r.watch_for is None and not r.left and not applier.tasks
    assert fake.looks == 0 and "carries on by itself" not in r.reason, r.reason


def test_another_address_than_the_jobs_is_never_carried_on_from(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = page(url="https://other.example/jobs/9")  # (the person took the tab to another employer's page)
    r.active_at = time.time() - 60
    for _ in range(3):
        assert run(applier._watched_past(r)) is False


@pytest.mark.parametrize("code, shown, marks, elsewhere", [
    ("cookie_banner", COOKIE_PAGE, {}, SEARCH),
    ("cookie_banner", COOKIE_PAGE, {}, {**page(url="https://acme.example/careers/jobs/77", actions=[]),
                                        "headings": ["Field Engineer"]}),
    ("notice_theirs", page(dialogs=[DIALOG]), {"heading": "AI notice"}, SEARCH),
    ("button_greyed", page(actions=GREYED), {"before": {"actions": GREYED}},
     {**page(url="https://acme.example/", actions=ON), "fields": []}),
    ("agreement_stayed", page(dialogs=[{"heading": "Profile", "buttons": []}]), {"heading": "Profile"}, SEARCH),
])
def test_browsing_elsewhere_on_the_same_site_is_never_taken_for_done(srv, monkeypatch, code, shown, marks, elsewhere):
    """The review of B2 (4): the person's tab on the employer's job search, another posting or its home page shows
    none of the stop's obstacle, and isn't this application's further step: still watched, never carried on."""
    applier, r, fake = stopped_at(srv, monkeypatch, code, shown, **marks)
    assert r.watch_for is not None
    fake.data = elsewhere
    r.active_at = time.time() - 60
    looks(applier, 4)
    assert r.status == "needs_you" and r.watch_for is not None and not applier.tasks
    fake.data = FURTHER  # (back, and on to the application's next step)
    looks(applier, 1)
    r.active_at = time.time() - 60  # (and still there a while)
    looks(applier, 3)
    assert r.status == "queued"


def test_mid_way_through_an_assessment_is_never_taken_for_back(srv, monkeypatch):
    """The review of B2 (2): a question page of the assessment, on the same site, looks like a step of a form; an
    assessment stays the person's until the site brings them back to the application's own page."""
    shown = page(actions=[{"id": "t", "text": "Take Assessment"}])
    applier, r, fake = stopped_at(srv, monkeypatch, "assessment", shown)
    fake.data = MID_ASSESSMENT
    r.active_at = time.time() - 60
    looks(applier, 4)
    assert r.status == "needs_you" and r.watch_for is not None and not applier.tasks
    fake.data = page(actions=ON)  # (back on the application's own page, the assessment's button gone)
    looks(applier, 1)
    r.active_at = time.time() - 60  # (and still there a while)
    looks(applier, 3)
    assert r.status == "queued"


def test_a_footer_cookie_link_that_stays_doesnt_keep_it_waiting_for_ever(srv, monkeypatch):
    """The review of B2 (3): the banner's own buttons, as the stop saw them, gone; the footer's Cookie Settings (or a
    floating button of no words) staying is no banner."""
    for after in ([{"id": "f", "text": "Cookie Settings", "cookie": True}], [{"id": "o", "text": "", "cookie": True}]):
        shown = page(actions=[{"id": "b", "text": "Agree and Proceed", "cookie": True},
                              {"id": "f", "text": "Cookie Settings", "cookie": True}])
        applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", shown)
        fake.data = page(actions=after)
        r.active_at = time.time() - 60
        looks(applier)
        assert r.status == "queued", after


def test_never_carried_on_onto_a_page_that_offers_a_submit(srv, monkeypatch):
    """The review of B2 (1a): the person answered the notice and went on through the form by hand to its review page:
    never carried on there, and the watch ends (its card says so instead of the desk carrying on by itself). The second
    review (7): nor carried on by itself when the person goes back from there to an earlier step, as its words say."""
    for review in (REVIEW, {**REVIEW, "url": URL, "actions": [{**REVIEW["actions"][0], "disabled": True}]}):
        applier, r, fake = stopped_at(srv, monkeypatch, "notice_theirs", page(dialogs=[DIALOG]), heading="AI notice")
        r.submit = True  # (Submit for me was on for it)
        fake.data, fake.text = review, "Review your application. Make sure everything is right."
        r.active_at = time.time() - 60
        looks(applier, 4)
        assert r.status == "needs_you" and r.watch_for is None and not r.left and not applier.tasks, review
        assert r.reason == "Over to you. Do it, then press Carry on." + pipeline._NOT_ONTO_A_SUBMIT, r.reason
        assert r.public()["watching"] is False
        # (back to the step it stopped on, the notice answered: still the person's Carry on)
        fake.data, fake.text = page(), ""
        r.active_at = time.time() - 60
        looks(applier, 4)
        assert r.status == "needs_you" and not applier.tasks and pipeline._NOT_ONTO_A_SUBMIT in r.reason, review
    assert pipeline._NOT_ONTO_A_SUBMIT == (" The page there now offers its Submit, so the desk no longer carries on by "
                                           "itself from this stop: press Carry on when you're ready.")


def test_after_a_carry_on_by_itself_submit_is_the_persons(srv, monkeypatch, job_apply_home):
    """The review of B2 (1b): a job the desk carried on by itself is never sent by itself, Submit for me or not: it
    waits on its review page for the person's own Submit, which lifts the hold and goes (as a try by itself's)."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    r.submit = True
    applier.auto_submit = True
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and r.carried_held and r.submit, (r.status, r.reason)
    r.status = "ready"  # (filled to its review page)
    applier.tasks.clear()
    run(applier._submit(r, by_person=False))  # (Submit for me's own press)
    assert r.status == "ready" and r.reason.endswith(pipeline._CARRIED_HELD_SAYS), r.reason
    applier.submit_now(r.job_id)  # (the person's Submit)
    assert not r.carried_held and list(applier.tasks) == [("submit", r.job_id)]


def test_a_page_that_looks_sent_is_never_carried_on_from_and_only_the_person_marks_it(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "notice_theirs", page(dialogs=[DIALOG]), heading="AI notice")
    fake.data, fake.text = THANKS, "Thank you for applying! Your application has been submitted."
    r.active_at = time.time() - 60
    looks(applier)
    assert (r.status, r.watch_for, r.left) == ("needs_you", None, False)
    assert r.looks_sent == "application has been submitted", r.looks_sent
    assert "Its page now says" in r.reason and "Looks sent: mark as applied" in r.reason
    assert pipeline._BY_ITSELF not in r.reason, r.reason  # (it no longer carries on by itself)
    assert any("after what you did there, so the desk didn't carry on" in line for line in r.log), r.log
    assert not applier.tasks and not applier.pressed and srv.tracker().get(r.job_id)["status"] != "applied"
    assert r.public()["looks_sent"] and r.public()["watching"] is False
    applier.mark_applied(r.job_id)
    assert r.status == "submitted" and r.public()["looks_sent"] == ""


def test_a_watched_carry_on_takes_its_turn_like_a_carry_on(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    applier.tasks.append(("apply", 5000))  # (another job waiting its turn)
    asked = []
    monkeypatch.setattr(applier, "go_on_for", lambda run: asked.append(run.job_id))
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and r.hands_on and r.load_reloaded and r.in_their_hands and r.watch_for is None
    assert applier.tasks[0] == ("apply", r.job_id)  # (first)
    assert r.job_id not in applier.pressed  # (no press of the person's: a pause they make holds it as any job)
    assert asked == [] and r.resumes == 0  # (nothing else released: not their press)
    assert any(CARRY in line for line in r.log), r.log
    assert r.submit is False  # (as after their Carry on: Submit for me only if it was on)
    assert r.carried == {f"cookie_banner {URL}": 1}
    assert r.carried_from == pipeline._carried_key("cookie_banner", COOKIE_PAGE)  # (its code and page as read)


@pytest.mark.parametrize("holds", ["blocker", "full", "same_site", "submit_waiting", "round"])
def test_a_watched_job_carries_on_only_when_it_could_start_now(srv, monkeypatch, holds):
    """The review of B2 (5): past its stop, but held (another job holds the queue for the person, as many as go at
    once are under way, a job is under way on its site, the person's Submit waits its turn, a round is on): still
    watched, its card still up, never queued to wait with its card gone; it goes once it can."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    applier.jobs_at_once = 2
    other = Run(999, "Other", "Other Co", status="running", url="https://other.example/apply")
    applier.runs[999] = other
    if holds == "blocker":
        other.status, other.need, other.blocking = "needs_you", "sign_in", True
    elif holds == "full":
        applier.jobs_at_once = 1
        applier._slots[999] = object()
    elif holds == "same_site":
        other.url = URL + "?other=1"
        applier._slots[999] = object()
    elif holds == "submit_waiting":
        applier.tasks.append(("submit", 999))
    else:
        other.status, other.need = "ready", ""
        applier.round_job, applier.round_at = 999, time.time()
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier, 4)
    assert r.status == "needs_you" and r.watch_for is not None and ("apply", r.job_id) not in applier.tasks, holds
    applier._slots.clear()
    applier.tasks.clear()
    other.status, other.blocking, applier.round_job = "submitted", False, None
    looks(applier, 1)
    assert r.status == "queued", holds


def test_one_watched_job_carried_on_at_a_time(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    second = srv.add_job(url="https://beta.example/apply", title="Tech", company="Beta")["job"]
    r2 = Run(second["id"], "Tech", "Beta", status="running", url="https://beta.example/apply")
    fake2 = FakeBrowser({**COOKIE_PAGE, "url": "https://beta.example/apply"})
    fake2.data = {**page(url="https://beta.example/apply")}  # (its banner answered too)
    shown2 = {**COOKIE_PAGE, "url": "https://beta.example/apply"}
    r2.page = FakeTab(fake2)
    applier.runs[second["id"]] = r2
    applier._pause(r2, "stuck", "Over to you. Do it, then press Carry on.", code="cookie_banner")
    assert applier._watch(r2, shown2)
    fake.data = page()
    r.active_at = r2.active_at = time.time() - 60
    looks(applier)
    assert [t[1] for t in applier.tasks] == [r.job_id] and r2.status == "needs_you" and r2.watch_for is not None


def test_the_persons_pause_queue_holds_a_watched_job(srv, monkeypatch):
    """The review of B2 (7): while the person has paused the queue nothing carries on by itself; when they carry the
    queue on, a watched job whose obstacle is gone goes then."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    applier.pause_queue()
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier, 4)
    assert r.status == "needs_you" and r.watch_for is not None and not applier.tasks
    applier.resume_queue()
    looks(applier, 1)
    assert r.status == "queued" and r.job_id not in applier.pressed


def test_the_look_as_its_pass_takes_the_tab(srv, monkeypatch, job_apply_home):
    """The review of B2 (5): as the pass of a job carried on by itself begins, its tab is looked at once more: changed
    since the look that carried it on (the person still at work there), or now looking sent, and it stops for them,
    its stop's card again (never marked applied by itself)."""
    for then, text in (("changed", ""), ("sent", "Thank you for applying! Your application has been submitted."),
                       ("same", "")):
        applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
        fake.data = page()
        r.active_at = time.time() - 60
        looks(applier)
        assert r.status == "queued" and r.carried_mark is not None, then
        r.status = "running"  # (its pass begins)
        if then == "changed":
            fake.data = page(fields=[{"id": "y", "label": "Years of experience", "kind": "text", "value": "4"}])
        elif then == "sent":
            fake.data, fake.text = THANKS, text
        went_on = run(applier._carried_still(r))
        assert r.carried_mark is None, then
        if then == "same":
            assert went_on is True and r.status == "running"
            continue
        assert went_on is False and (r.status, r.need, r.code) == ("needs_you", "stuck", "cookie_banner"), then
        assert r.reason.startswith("Over to you. Do it, then press Carry on."), r.reason
        assert pipeline._BY_ITSELF not in r.reason and srv.tracker().get(r.job_id)["status"] != "applied"
        if then == "sent":
            assert r.looks_sent and "Looks sent: mark as applied" in r.reason, r.reason
        else:
            assert "the page changed just then" in r.reason and not r.looks_sent, r.reason
        # (and the pass ends there, nothing driven: the fake browser has nothing else)
        r.carried_mark, r.status = 1, "running"
        run(applier._drive(r))
        assert r.status == "needs_you", then


def test_carried_on_by_itself_at_most_twice_from_one_stop_and_page(srv, monkeypatch):
    """The review of B2 (6): the same stop on the same page after two carry ons by itself: its card says to press
    Carry on, and nothing is watched. A stop that repeats and is watched again isn't alerted again nor its tab brought
    up again; the one at the cap is (the second review: it's the person's press now, so they're told)."""
    config.set_setting("quiet_browser", False)  # (the tab is brought up: the desk is not quiet)
    from job_apply import phone
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    monkeypatch.setattr(applier, "_person_at", lambda run: None)
    alerts = phone.PhoneAlerts(applier, srv.tracker)
    run(applier._bring_forward(r, ("cookie_banner", COOKIE_PAGE)))
    assert r.page.brought == 1  # (its first stop: brought up)
    for n in (1, 2):
        fake.data = page()
        r.active_at = time.time() - 60
        looks(applier)
        assert r.status == "queued" and r.carried == {f"cookie_banner {URL}": n}, n
        fake.data = COOKIE_PAGE  # (its pass stops on the same banner again)
        run(applier._bring_forward(r, ("cookie_banner", COOKIE_PAGE)))
        assert again(applier, r, COOKIE_PAGE) is (n < 2), n
        assert r.status == "needs_you", n
        quiet = n < 2  # (watched again: no alert, not brought up; at the cap: both)
        assert r.repeat_stop is quiet and r.public()["repeat_stop"] is quiet, n
        assert r.page.brought == (1 if quiet else 2), n
        assert any(k.startswith(f"{r.job_id}:") for k in alerts.due()) is not quiet, n
    assert r.watch_for is None and not r.left and "carries on by itself" not in r.reason, r.reason
    assert r.reason == "Over to you. Do it, then press Carry on."


def test_a_carry_on_by_itself_offers_no_fix_and_lets_its_listening_go(srv, monkeypatch):
    """A4 and B2: a stop where the person may fix a box by hand (step_not_saved is both CORRECTABLE and watched) keeps
    its boxes and listens for their own changes in its tab, for their Carry on. A carry on by itself isn't their Carry
    on: nothing is offered to be remembered, and the boxes and the listening are let go, never left open."""
    assert "step_not_saved" in pipeline.CORRECTABLE and "step_not_saved" in WATCHED_STOPS
    applier, r, fake = stopped_at(srv, monkeypatch, "step_not_saved", page(errors=["Fix this"]))
    r.stop_boxes = {"url": URL, "headings": ("Your experience",), "boxes": {}, "acts": 0}
    before = FakeBrowser.unmarked
    fake.data = copy.deepcopy(FURTHER)
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and r.stop_boxes is None and r.remember_offers == []
    assert FakeBrowser.unmarked == before + 1  # (its tab's listening let go)


def test_a_watched_carry_on_never_presses_anything(srv, monkeypatch):
    """The fake browser has peek and lost only: a click, a fill or a press would raise."""
    shown = page(actions=[{"id": "t", "text": "Take Assessment"}])
    applier, r, fake = stopped_at(srv, monkeypatch, "assessment", shown)
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and fake.looks >= 2


# ------------------------------------------------------------------------------------- the second review of B2
def carry_by_itself(applier, r, fake):
    """Its obstacle gone and the tab still: carried on by itself; then its pass begins (its task taken)."""
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and r.carried_from, (r.status, r.reason)
    r.status = "running"
    applier._cancel(r.job_id)


def test_another_step_at_the_same_address_after_a_carry_on_by_itself_is_alerted(srv, monkeypatch):
    """The second review of B2 (N1): a single-address site (Workday's steps share one) carried on by itself, its pass
    stopping on a later step for the same reason: a new stop, so it's alerted and its tab brought up. Only the very
    page it went on from, watched again, is quiet."""
    config.set_setting("quiet_browser", False)  # (the tab is brought up: the desk is not quiet)
    from job_apply import phone
    greyed = page(actions=[{"id": "n", "text": "Next", "disabled": True}])
    applier, r, fake = stopped_at(srv, monkeypatch, "button_greyed", greyed,
                                  before={"actions": [{"text": "Next", "disabled": True}]})
    monkeypatch.setattr(applier, "_person_at", lambda run: None)
    fake.data = page(actions=[{"id": "n", "text": "Next"}])
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and r.carried_from
    r.status = "running"
    applier._cancel(r.job_id)
    later = {"url": URL, "headings": ["Voluntary Disclosures"],
             "fields": [{"id": "v", "label": "Veteran status", "kind": "select"}],
             "actions": [{"id": "n", "text": "Save and Continue", "disabled": True}], "dialogs": []}
    fake.data = later
    run(applier._bring_forward(r, ("button_greyed", later)))
    applier._pause(r, "stuck", "Greyed. Fix it, then press Carry on.", code="button_greyed")
    assert applier._watch(r, later, before={"actions": [{"text": "Save and Continue", "disabled": True}]})
    assert r.repeat_stop is False and r.public()["repeat_stop"] is False and r.page.brought == 1
    assert any(k.startswith(f"{r.job_id}:") for k in phone.PhoneAlerts(applier, srv.tracker).due())


def test_a_bot_check_after_a_carry_on_by_itself_is_brought_up_and_alerted(srv, monkeypatch):
    """The second review of B2 (N5): the pass a carry on by itself began meets a bot check at the same address: brought
    up and alerted as any bot check (only a watched stop that repeats is quiet)."""
    config.set_setting("quiet_browser", False)  # (the tab is brought up: the desk is not quiet)
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    monkeypatch.setattr(applier, "_person_at", lambda run: None)
    carry_by_itself(applier, r, fake)
    fake.data = {**page(), "headings": ["Step 3"]}
    run(applier._bring_forward(r))  # (as _after_a_stall does before its bot_check pause)
    applier._pause(r, "bot_check", "A bot check.", code="bot_check")
    assert r.page.brought == 1 and r.repeat_stop is False and r.public()["repeat_stop"] is False
    assert r.carried_from == ""  # (nothing after it is taken for the stop it went on from)
    # (nor with the watched stop's own page and code given, once the pass met another stop since)
    run(applier._bring_forward(r, ("cookie_banner", COOKIE_PAGE)))
    assert r.page.brought == 2


def test_a_closed_tab_ends_its_watch_and_its_words(srv, monkeypatch):
    """The second review of B2 (N2): a watched stop whose tab was closed or lost: no tab to watch, so its card no
    longer says the desk carries on by itself (its Carry on opens the job again)."""
    for how in ("closed", "none"):
        applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
        if how == "closed":
            fake.lost = lambda tab: "closed"
        else:
            r.page = None
        looks(applier)
        assert r.watch_for is None and not r.left and r.public()["watching"] is False, how
        assert r.reason == "Over to you. Do it, then press Carry on.", (how, r.reason)


def test_a_paused_queue_says_it_holds_the_watched_card(srv, monkeypatch):
    """The second review of B2 (N3): while the person has paused the queue, a watched card says the desk won't carry
    on by itself until they carry the queue on; once they do, it says again that it will (and does)."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    applier.pause_queue()
    assert r.reason == "Over to you. Do it, then press Carry on." + pipeline._BY_ITSELF_PAUSED, r.reason
    assert pipeline._BY_ITSELF_PAUSED == " The queue is paused, so the desk won't carry on by itself until you carry " \
        "the queue on."
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier, 4)
    assert r.status == "needs_you" and pipeline._BY_ITSELF not in r.reason and r.public()["watching"], r.reason
    applier.resume_queue()
    assert r.reason == "Over to you. Do it, then press Carry on." + pipeline._BY_ITSELF, r.reason
    looks(applier, 1)
    assert r.status == "queued"
    # (a queue paused some other way, a restart's: said at the next look; and a stop watched while paused says so)
    applier, r, fake = stopped_at(srv, monkeypatch, "no_step_button", page())
    applier.paused = True
    looks(applier, 1)
    assert r.reason.endswith(pipeline._BY_ITSELF_PAUSED), r.reason
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    applier.paused = True
    assert again(applier, r, COOKIE_PAGE) and r.reason.endswith(pipeline._BY_ITSELF_PAUSED), r.reason


def test_a_carry_on_by_itself_called_off_at_pass_start_holds_nothing(srv, monkeypatch):
    """The second review of B2 (N4): the look as its pass takes the tab called the carry on off: the desk never carried
    on, so Submit for me isn't held for it and its card is a new one, alerted."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and r.carried_held
    r.repeat_stop = True  # (from a stop before)
    fake.data = page(fields=[{"id": "y", "label": "Years of experience", "kind": "text", "value": "4"}])
    assert run(applier._carried_still(r)) is False
    assert r.status == "needs_you" and r.carried_held is False and r.repeat_stop is False
    assert "carried on by itself" not in r.reason, r.reason


def test_no_stale_repeat_silences_a_later_card(srv, monkeypatch):
    """The second review of B2 (5): a repeat is quiet only while it's watched; a card said again by the desk's own try
    (B3's _stop_again) or a stop it no longer watches is alerted."""
    from job_apply import phone
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    alerts = phone.PhoneAlerts(applier, srv.tracker)
    r.repeat_stop = True
    assert r.quiet_repeat() and not any(k.startswith(f"{r.job_id}:") for k in alerts.due())
    applier._unwatch(r)
    assert not r.repeat_stop and any(k.startswith(f"{r.job_id}:") for k in alerts.due())
    r.repeat_stop = True  # (left by anything that ends the watch without saying so)
    assert not r.quiet_repeat() and r.public()["repeat_stop"] is False
    monkeypatch.setattr(applier, "_leave_for_person", lambda *a, **k: None)
    r.retry_stop = ("Over to you. Do it, then press Carry on.", "cookie_banner")
    applier._stop_again(r, "you were at its tab")
    assert r.repeat_stop is False


def test_submit_for_me_never_sends_a_job_carried_on_by_itself_at_its_review_page(srv, monkeypatch):
    """The second review of B2 (6): _finish's own hold, apart from _submit's: a job carried on by itself reaches its
    review page with Submit for me on, and Submit isn't pressed; its card says why. Without the hold, it is."""
    job = srv.add_job(url=URL, title="Technician", company="Acme")["job"]
    applier = Applier(srv)
    applier.auto_submit = True
    sent = []

    async def submit(r, by_person=True, **more):
        sent.append(r.job_id)

    async def nothing(r, data):  # (a page with no words: what to look at on one is test_look_over.py's)
        return []

    monkeypatch.setattr(applier, "_submit", submit)
    monkeypatch.setattr(applier, "_to_look_at", nothing)
    data = {"url": "https://example.wd1.myworkdayjobs.com/x/review", "headings": ["Review"], "fields": [],
            "actions": [], "errors": []}
    r = Run(job["id"], "Technician", "Acme", submit=True, carried_held=True)
    run(applier._finish(r, data, ""))
    assert (r.status, sent) == ("ready", []), (r.status, r.reason, sent)
    assert r.reason.endswith(pipeline._CARRIED_HELD_SAYS), r.reason
    r = Run(job["id"], "Technician", "Acme", submit=True)  # (not carried on by itself: sent as asked)
    run(applier._finish(r, data, ""))
    assert sent == [job["id"]], sent


def test_the_persons_carry_on_is_never_taken_for_a_carry_on_by_itself(srv, monkeypatch):
    """The second review of B2 (A4's race): the person pressed Carry on and the desk reads what they changed by hand
    (corrections) while the queue looks at its watched tabs: the job is theirs to carry on, never carried on by itself
    meanwhile, and never held from Submit for that."""
    applier, r, fake = stopped_at(srv, monkeypatch, "step_not_saved", page(errors=["Fix this"]))
    r.stop_boxes = {"url": URL, "headings": ("Your experience",), "boxes": {}, "acts": 0}
    monkeypatch.setattr(applier, "_corrections_on", lambda: True)
    fake.data = copy.deepcopy(FURTHER)
    r.active_at = time.time() - 60

    async def offers(run_, tab, kept):  # (the person's changes read; meanwhile the queue looks at its watched tabs)
        for _ in range(3):
            await applier._pick_up_left()
        return []

    monkeypatch.setattr(applier, "_offers", offers)
    run(applier.corrections(r.job_id))
    assert r.status == "needs_you" and not r.carried_held and not r.carried and not applier.tasks, r.status
    assert not applier._correcting
    applier.resume(r.job_id)
    assert r.status == "queued" and r.job_id in applier.pressed and not r.carried_held


def test_a_later_carry_on_by_itself_called_off_keeps_an_earlier_ones_hold(srv, monkeypatch):
    """The third review of B2 (T1): carried on by itself from a cookie banner (held from Submit for me), its pass stops
    later on a notice that is the person's; carried on by itself again, but called off as its pass takes the tab (they
    typed in a box meanwhile). The desk did carry this job on by itself once, so the hold stays: the person's Carry on
    then fills it to its review page, and Submit for me doesn't send it. Only their own Submit lifts it."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    r.submit = True
    applier.auto_submit = True
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued" and r.carried_held
    r.status = "running"
    assert run(applier._carried_still(r)) is True  # (its pass takes the tab, unchanged: it goes on)
    applier._cancel(r.job_id)
    notice = {"url": URL + "/step3", "headings": ["Your experience"],
              "fields": [{"id": "y", "label": "Years of experience", "kind": "text"}], "actions": [],
              "dialogs": [{"heading": "AI notice", "buttons": [{"id": "a", "text": "I Agree"}]}]}
    fake.data = notice
    applier._pause(r, "stuck", "Read the notice, then press Carry on here.", code="notice_theirs")
    assert applier._watch(r, notice, heading="AI notice") and r.carried_held
    fake.data = {**notice, "dialogs": []}  # (they agree to it: carried on by itself again)
    r.active_at = time.time() - 60
    looks(applier)
    assert r.status == "queued"
    r.status = "running"
    fake.data = {**notice, "dialogs": [], "fields": [{"id": "y", "label": "Years of experience", "kind": "text",
                                                      "value": "4"}]}
    assert run(applier._carried_still(r)) is False and r.status == "needs_you"
    assert r.carried_held is True  # (the first carry on's hold, kept)
    applier.resume(r.job_id)  # (the person's Carry on: never lifts it)
    assert r.carried_held is True
    sent = []

    async def submit(r_, by_person=True, **more):
        sent.append(r_.job_id)

    async def nothing(r, data):  # (a page with no words: what to look at on one is test_look_over.py's)
        return []

    monkeypatch.setattr(applier, "_submit", submit)
    monkeypatch.setattr(applier, "_to_look_at", nothing)
    review = {"url": URL + "/review", "headings": ["Review"], "fields": [], "actions": [], "errors": []}
    run(applier._finish(r, review, ""))
    assert (r.status, sent) == ("ready", []) and r.reason.endswith(pipeline._CARRIED_HELD_SAYS), (r.status, r.reason)
    applier.submit_now(r.job_id)  # (their own Submit: the hold goes, and it's sent)
    assert not r.carried_held and ("submit", r.job_id) in applier.tasks


def test_a_carry_on_by_itself_called_off_with_no_earlier_one_holds_nothing(srv, monkeypatch):
    """Its first carry on by itself, called off as its pass takes the tab: nothing held (Submit for me as they set
    it)."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert r.carried_held and not r.carried_prior
    r.status = "running"
    fake.data = page(fields=[{"id": "y", "label": "Years of experience", "kind": "text", "value": "4"}])
    assert run(applier._carried_still(r)) is False and r.carried_held is False


def test_the_persons_carry_on_during_the_look_itself_is_never_taken_for_one_by_itself(srv, monkeypatch):
    """The third review of B2: the person's Carry on (corrections) begins while _pick_up_left is between its awaits,
    after it checked: checked again just before the job is queued, so it's theirs, never carried on by itself."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    fake.data = page()
    r.active_at = time.time() - 60

    async def drop_mark(run_):  # (the await the person's press lands in)
        applier._correcting.add(run_.job_id)

    monkeypatch.setattr(applier, "_drop_mark", drop_mark)
    looks(applier)
    assert r.status == "needs_you" and not r.carried_held and not r.carried and not applier.tasks, r.status
    applier._correcting.clear()
    applier.resume(r.job_id)
    assert r.status == "queued" and r.job_id in applier.pressed and not r.carried_held


def test_a_carry_on_by_itself_the_queue_refuses_drops_its_words(srv, monkeypatch):
    """The second review of B2: past its stop, but the queue won't take it (gone, or marked applied meanwhile): its
    card no longer says it carries on by itself."""
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)

    def refuse(*a, **k):
        raise KeyError(r.job_id)

    monkeypatch.setattr(applier, "enqueue", refuse)
    fake.data = page()
    r.active_at = time.time() - 60
    looks(applier)
    assert not r.left and r.reason == "Over to you. Do it, then press Carry on.", r.reason
    assert not r.carried_held and not r.carried


# ----------------------------------------------------------------- the desk's own tries, and the person's hands
def test_a_watch_never_fights_the_desks_own_timed_tries(srv, monkeypatch):
    for held in ("retry_at", "retry_on_start", "site_gave_up", "auto_trying"):
        applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
        fake.data = page()
        r.active_at = time.time() - 60
        setattr(r, held, time.time() + 600 if held == "retry_at" else True)
        looks(applier)
        assert r.status == "needs_you" and not applier.tasks and r.watch_for is None and not r.left, held
        assert fake.looks == 0, held  # (not even looked at: the tries and their card are the desk's)
        assert "carries on by itself" not in r.reason, (held, r.reason)


def test_a_job_the_site_refused_is_never_set_to_be_watched(srv, monkeypatch):
    for code in sorted(SITE_ERRORS):
        applier, r, _ = stopped_at(srv, monkeypatch, code, COOKIE_PAGE)
        assert r.watch_for is None, code


def test_skip_and_undo_end_a_watch_and_never_carry_the_job_on(srv, monkeypatch):
    applier, r, fake = stopped_at(srv, monkeypatch, "cookie_banner", COOKIE_PAGE)
    monkeypatch.setattr(applier, "_close_job_tabs", lambda run: asyncio.sleep(0))
    fake.data = page()
    r.active_at = time.time() - 60
    run(applier.skip(r.job_id))
    assert r.watch_for is None and r.status == "skipped"
    looks(applier)
    assert r.status == "skipped" and not applier.tasks  # (a skipped job is never carried on)
    run(applier.unskip(r.job_id))
    assert r.watch_for is None and not r.left and r.status == "queued"  # (Undo: queued afresh, in no watch)


# ----------------------------------------------------------------------------------------------------- learning
def test_carrying_on_by_itself_learns_only_at_no_step_button(srv, job_apply_home, monkeypatch):
    monkeypatch.setattr(Applier, "_looks_past", lambda *a: True)
    for code, marks, shown, learns in (
            ("notice_theirs", {"heading": "AI notice"}, page(dialogs=[DIALOG]), False),
            ("no_step_button", {}, page(), True)):
        applier, r, fake = stopped_at(srv, monkeypatch, code, shown, **marks)
        _hand(r, code)  # (a press the person made, heard at the stop, by hand)
        fake.data = copy.deepcopy(MOVED)
        r.active_at = time.time() - 60
        looks(applier)
        assert r.status == "queued" and r.hand_stop is not None, code  # (carried on by itself; nothing learned yet)
        assert learned.lookup(PLACE, "0123456789abcdef") is None
        r.status, r.need, r.reason = "running", "", "Working on it"  # (the pass after it, its first look)
        run(applier._learn_from_hand(r, MOVED, ""))
        assert (learned.lookup(PLACE, "0123456789abcdef") is not None) is learns, code
        learned.forget(PLACE, "0123456789abcdef") if learns else None
    assert WORDS


# ------------------------------------------------------------------------------------- the whole desk, a browser
@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    monkeypatch.setattr(pipeline, "CARRY_ON_SETTLE", 1)


def set_profile(home: Path, **settings):
    path = home / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["settings"].update(settings)
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")


def over(applier, body):
    async def go():
        applier.start()
        try:
            return await body(applier)
        finally:
            await applier.stop()
    return run(go())


async def stopped(applier, job, code, submit=False):
    r = applier.enqueue(job["id"], submit=submit)
    await until(lambda: r.status == "needs_you" and r.code == code, about=state(r))
    await until(lambda: r.public()["watching"], about=state(r))
    return r


async def carried(r, then="ready"):
    await until(lambda: any(CARRY in line for line in r.log), timeout=45, about=state(r))
    await until(lambda: r.status not in ("queued", "running"), about=state(r))
    return r


@needs_browser
def test_a_cookie_banner_the_person_answers_carries_on_by_itself(srv, quick, job_apply_home):
    """And after it, Submit for me on, the desk stops at the review page for the person's own Submit (the review of
    B2, 1b): nothing is sent by itself. The page keeps a Cookie Settings link in its footer (3)."""
    job = srv.add_job(url=fixture_url("site/cookie-agree-only.html") + "?steps=1", title="FSE",
                      company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def body(applier):
        r = await stopped(applier, job, "cookie_banner", submit=True)
        assert r.reason.startswith("Example Fab") or "cookie banner" in r.reason, r.reason
        assert "then press Carry on." + pipeline._BY_ITSELF in r.reason, r.reason
        await r.page.click("#consent_prompt_submit")  # the person, in the desk's browser window
        await carried(r)
        await asyncio.sleep(1)
        return r, await r.page.evaluate("() => [window.accepted, window.sent]")

    r, (accepted, sent) = over(applier, body)
    assert accepted == 1 and r.resumes == 0 and r.status == "ready", (r.status, r.reason, r.log)
    assert sent == 0 and r.carried_held and r.reason.endswith(pipeline._CARRIED_HELD_SAYS), (sent, r.reason)
    assert not any(line.startswith("accepted cookies") for line in r.log), r.log  # (the desk accepted nothing)


@needs_browser
def test_a_banner_over_a_one_page_form_is_left_to_the_persons_carry_on(srv, quick, job_apply_home):
    """The review of B2 (1a, 3): the banner is over a form whose own button is its Submit: never watched, and its card
    says only to press Carry on."""
    job = srv.add_job(url=fixture_url("site/cookie-agree-only.html"), title="FSE", company="Example Fab")["job"]
    applier = Applier(srv)

    async def body(applier):
        r = applier.enqueue(job["id"])
        await until(lambda: r.status == "needs_you" and r.code == "cookie_banner", about=state(r))
        return r

    r = over(applier, body)
    assert r.watch_for is None and not r.left and r.public()["watching"] is False
    assert "then press Carry on." in r.reason and "carries on by itself" not in r.reason, r.reason


@needs_browser
def test_a_notice_thats_theirs_carries_on_once_its_answered(srv, quick, job_apply_home):
    job = srv.add_job(url=fixture_url("site/notice-then-send.html"), title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)

    async def body(applier):
        r = await stopped(applier, job, "notice_theirs")
        assert r.watch_for["heading"] == "Notice about our hiring tools"
        await r.page.click("#agree")  # the person presses its I Agree
        await carried(r)
        return r, await r.page.evaluate("() => window.sent")

    r, sent = over(applier, body)
    assert (r.status, r.resumes, sent) == ("ready", 0, 0), (r.status, r.reason, r.log)


@needs_browser
def test_a_greyed_next_carries_on_once_it_comes_on(srv, quick, job_apply_home, tmp_path):
    job = srv.add_job(url=fixture_url("site/greyed-next.html"), title="TA Coordinator", company="Example Fab")["job"]
    (tmp_path / "resume.pdf").write_bytes(b"%PDF-1.4\n% made up\n")
    applier = Applier(srv)

    async def body(applier):
        r = await stopped(applier, job, "button_greyed")
        assert "“Next” is greyed out" in r.reason and "carries on by itself" in r.reason, r.reason
        await r.page.set_input_files("#cv", str(tmp_path / "resume.pdf"))
        await r.page.evaluate("() => document.querySelector('button').disabled = false")  # (what the site does)
        await carried(r)
        return r

    over(applier, body)


@needs_browser
def test_a_greyed_submit_is_never_watched(srv, quick, job_apply_home, tmp_path):
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "apply.html").write_text(
        "<!doctype html><html><head><title>Apply</title></head><body><h1>Review your application</h1>"
        "<form onsubmit='return false'><p>Look it over.</p><button type='submit' disabled>Submit application</button>"
        "</form></body></html>", encoding="utf-8")
    job = srv.add_job(url=(folder / "apply.html").resolve().as_uri(), title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)

    async def body(applier):
        r = applier.enqueue(job["id"])
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        await asyncio.sleep(2)
        return r

    r = over(applier, body)
    assert r.code == "button_greyed", (r.code, r.reason, r.log)
    assert r.watch_for is None and not r.left and r.public()["watching"] is False
    assert "then press Carry on" in r.reason and "carries on by itself" not in r.reason, r.reason


@needs_browser
def test_an_assessment_carries_on_once_the_site_brings_them_back(srv, quick, job_apply_home):
    vendor = fixture_url("site/assessment-vendor.html")
    start = fixture_url("site/assessment-start.html")
    job = srv.add_job(url=f"{start}?vendor={vendor}", title="CSR", company="Example Stores")["job"]
    applier = Applier(srv)

    async def body(applier):
        r = await stopped(applier, job, "assessment")
        assert "press Carry on here." + pipeline._BY_ITSELF_HERE in r.reason, \
            r.reason
        # (the desk never pressed Take Assessment: no tab of the vendor's)
        assert not any(t.url.split("?")[0].endswith("assessment-vendor.html") for t in r.page.context.pages)
        await r.page.goto(f"{start}?done=1")  # what the vendor's hand-back does
        await carried(r)
        return r

    over(applier, body)


@needs_browser
def test_a_page_that_looks_sent_is_never_carried_on_from_in_a_browser(srv, quick, job_apply_home, monkeypatch):
    monkeypatch.setattr(pipeline, "CARRY_ON_SETTLE", CARRY_ON_SETTLE)
    job = srv.add_job(url=fixture_url("site/notice-then-send.html"), title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)

    async def body(applier):
        r = await stopped(applier, job, "notice_theirs")
        assert await r.page.evaluate("() => window.sent") == 0
        # The person answers the notice, goes on to the review page and sends the application itself: in one turn
        # of the page, so no look of the desk's lands on the review page between (there its watch ends, as its own
        # test says, and this one waited for ever: CI, Dec 4)
        await r.page.evaluate("""() => { document.querySelector('#agree').click();
          document.querySelector('#next').click(); document.querySelector('#review button').click(); }""")
        await until(lambda: r.looks_sent, timeout=45, about=state(r))
        await asyncio.sleep(CARRY_ON_SETTLE + 4)  # (the settle passes: still not carried on)
        return r, await r.page.evaluate("() => window.sent")

    r, sent = over(applier, body)
    assert sent == 1 and "submitted" in r.looks_sent, (sent, r.looks_sent)
    assert (r.status, r.need) == ("needs_you", "stuck") and not r.left and r.watch_for is None
    assert not applier.tasks and r.job_id not in applier.pressed
    assert srv.tracker().get(job["id"])["status"] != "applied"
    assert not any(CARRY in line for line in r.log), r.log
    assert "carries on by itself" not in r.reason and "Looks sent: mark as applied" in r.reason, r.reason
    applier.mark_applied(job["id"])  # (the person's press, Looks sent: mark as applied)
    assert r.status == "submitted"


# ----------------------------------------------------------------------------------------------- the desk's page
@needs_browser
def test_the_page_says_a_job_is_watched_and_leads_a_sent_looking_one_with_looks_sent(srv, job_apply_home, monkeypatch):
    desk = _canned_desk(srv, monkeypatch, _state("state-stops.json"))

    async def body(page):
        await page.wait_for_selector("[data-task]")
        return await page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('[data-task]')]
          .filter((t) => ['70', '71', '6'].includes(t.dataset.task)).map((t) => [t.dataset.task, {
            watching: t.dataset.watching || '',
            buttons: [...t.querySelectorAll('button[data-job-act]')].map((b) => [b.innerText, b.dataset.jobAct])}]))""")

    seen = _on_canned_page(desk, "home", body)
    assert seen["71"]["watching"] == "1" and seen["70"]["watching"] == "" and seen["6"]["watching"] == "", seen
    # (the card of a tab that looks sent: its first button is the person's one press that marks it applied)
    assert seen["70"]["buttons"][0] == ["Looks sent: mark as applied", "applied"], seen
    assert ["Carry on", "resume"] in seen["70"]["buttons"], seen
    assert all(b[0] != "Looks sent: mark as applied" for b in seen["71"]["buttons"] + seen["6"]["buttons"]), seen

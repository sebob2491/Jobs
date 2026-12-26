"""The desk's own press of Submit ("Submit for me"): the button it looked over, in the tab it looked over, with nothing
changed since, or none. What a site can put between the last look and the click is on last-press.html, opened as the
desk takes its keepsake of the page (after the look, before the press)."""

import json

import pytest

from job_apply import pipeline
from job_apply.browser import confirmations
from job_apply.pipeline import Applier

from conftest import fixture_url
from test_pipeline import run, state, until

pytestmark = pytest.mark.usefixtures("quick")


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)


def apply(srv, query="", at_keepsake=None, then=None):
    """An application on last-press.html with Submit for me on. `at_keepsake(applier, page, n)`: what happens as the
    desk takes its keepsake before the n-th press it is about to make. `then(applier, run)`: what the person does once
    it has stopped. The run, and what each Submit there did."""
    job = srv.add_job(url=fixture_url("site/last-press.html") + (f"?{query}" if query else ""), title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = True
    shoot, taken = srv.browser.screenshot, []
    did = {}  # (what the page stored, told as it stores it: a skipped job's tab is closed, and no other can be asked)

    async def go():
        tab = await srv.browser.page()
        await tab.goto(fixture_url("site/last-press.html"))
        await tab.evaluate("localStorage.clear()")
        await tab.context.expose_function("told", lambda k, v: did.update({k: v}))

        async def screenshot(*args, **kwargs):
            out = await shoot(*args, **kwargs)
            if at_keepsake is not None and kwargs.get("full_page"):
                taken.append(1)
                await at_keepsake(applier, applier.runs[job["id"]].page, len(taken))
            return out
        srv.browser.screenshot = screenshot
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            if then is not None:
                await then(applier, r)
                await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, {k: int(did.get(k) or 0) for k in ("sent", "first", "other")}, json.loads(did.get("what") or "{}")
        finally:
            srv.browser.screenshot = shoot
            await applier.stop()
    return run(go())


def test_it_goes_where_nothing_stands_between(srv):
    r, did, what = apply(srv)
    assert (r.status, did["sent"], what["ln"]) == ("submitted", 1, "Rivera"), (r.reason, r.log)


@pytest.mark.parametrize("kind, said", [("waiver", "\u201cArbitration agreement\u201d is open over the page"),
                                        ("survey", "\u201cHow was it to apply?\u201d is open over the page"),
                                        ("updates", "a window with a Submit of its own is open over the page")])
def test_a_window_over_the_review_page_is_the_persons(srv, kind, said):
    r, did, _ = apply(srv, f"dialog={kind}")
    assert r.status == "ready" and did == {"sent": 0, "first": 0, "other": 0}, (r.reason, did)
    assert any(said in line for line in r.look_at), r.look_at


@pytest.mark.parametrize("kind", ["waiver", "updates"])
def test_a_window_that_opens_after_the_look_is_the_persons_too(srv, kind):
    async def opens(applier, page, n):
        await page.evaluate(f"openDialog({kind!r})")
    r, did, _ = apply(srv, at_keepsake=opens)
    assert r.status == "ready" and did == {"sent": 0, "first": 0, "other": 0}, (r.reason, did)
    assert "open over the page" in " ".join(r.look_at), r.look_at


def test_a_box_the_site_writes_over_after_the_look_is_looked_at_again(srv):
    """(its review page shows its boxes here, so what the site writes in one after the look is seen)"""
    async def writes(applier, page, n):
        if n == 1:
            await page.evaluate("""() => document.querySelector('.g').insertAdjacentHTML('afterbegin',
              '<label for="l2">Last Name</label><input id="l2" value="1729">')""")
    r, did, _ = apply(srv, at_keepsake=writes)
    assert r.status == "ready" and did["sent"] == 0, (r.reason, did)
    assert any("1729" in line for line in r.look_at), r.look_at


def test_a_change_that_is_nothing_to_look_at_still_goes(srv):
    async def draws(applier, page, n):
        if n == 1:
            await page.evaluate("document.querySelector('.g').insertAdjacentHTML('afterbegin', "
                                "'<label for=\"more\">Anything to add?</label><input id=\"more\">')")
    r, did, _ = apply(srv, at_keepsake=draws)
    assert (r.status, did["sent"]) == ("submitted", 1), (r.reason, r.look_at)


def test_a_page_that_keeps_changing_is_left_for_the_person(srv):
    async def draws(applier, page, n):
        await page.evaluate("document.querySelector('.g').insertAdjacentHTML('afterbegin', "
                            "'<label>Anything to add? <input></label>')")

    async def theirs(applier, r):
        assert r.status == "ready" and r.look_at == ["the page kept changing as the desk was about to send it"]
        applier.submit_now(r.job_id)
    r, did, _ = apply(srv, at_keepsake=draws, then=theirs)
    assert (r.status, did["sent"]) == ("submitted", 1), (r.reason, did)


def test_a_tab_the_site_opens_meanwhile_is_never_pressed_in(srv):
    async def opens(applier, page, n):
        await page.evaluate("""() => { const w = window.open('about:blank');
          w.document.write('<h1>Join us</h1><form onsubmit="opener.count(\\'other\\'); return false">'
            + '<label for=e>Email</label><input id=e><button type=submit>Submit</button></form>'); }""")
    r, did, _ = apply(srv, at_keepsake=opens)
    assert (r.status, did["sent"], did["other"]) == ("submitted", 1, 0), (r.reason, did)


@pytest.mark.parametrize("switch", ["auto_submit", "submit", "hold_submits", "skipped"])
def test_turned_off_as_its_about_to_go_it_isnt_sent(srv, switch):
    async def off(applier, page, n):
        r = next(iter(applier.runs.values()))
        if switch == "submit":
            r.submit = False
        elif switch == "skipped":
            r.status = "skipped"
        else:
            setattr(applier, switch, switch == "hold_submits")
    r, did, _ = apply(srv, at_keepsake=off)
    assert did["sent"] == 0 and r.status == ("skipped" if switch == "skipped" else "ready"), (r.reason, did)


@pytest.mark.parametrize("query, sent, said", [
    ("button=agrees", 0, "agrees to more than sending the application"),
    ("button=joins", 0, "agrees to more than sending the application"),
    ("button=certifies", 1, ""), ("certify", 1, ""), ("button=two", 1, "")])
def test_the_words_on_the_button_are_read(srv, query, sent, said):
    r, did, what = apply(srv, query)
    assert did["sent"] == sent and (r.status == "submitted") == bool(sent), (r.reason, r.look_at)
    assert said in " ".join(r.look_at)
    if query == "button=two":
        assert what["how"] == "Submit"


@pytest.mark.parametrize("query", ["button=certifies", "certify"])
def test_certifying_is_the_persons_with_notices_left_to_them(srv, job_apply_home, query):
    path = job_apply_home / "profile.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("settings:\n", "settings:\n  accept_notices: false\n", 1) if "settings:\n" in text
                    else text + "\nsettings:\n  accept_notices: false\n", encoding="utf-8")
    r, did, _ = apply(srv, query)
    assert r.status == "ready" and did["sent"] == 0, (r.reason, did)
    assert "certifies its answers for you" in " ".join(r.look_at)


def test_a_certifications_words_are_no_confirmation(srv):
    r, did, _ = apply(srv, "second")
    assert r.status == "needs_you" and (did["first"], did["sent"]) == (1, 0), (r.reason, did)
    assert not confirmations("I certify that the application submitted by me is accurate and complete.")
    assert not confirmations("I declare, for this application, that the application was submitted truthfully.")
    assert confirmations("Your application was submitted.") and confirmations("Thank you for applying!")


def test_what_the_site_writes_as_the_desk_goes_on_from_a_step_is_looked_at(srv, monkeypatch):
    """Between the look over a step and its Next: the wrong name goes on with the step, so it's looked at as it goes."""
    before = Applier._before_press

    async def writes(self, r, ps, lap):
        then = await before(self, r, ps, lap)
        if lap.kind == "form":
            await r.page.evaluate("document.getElementById('ln') && (document.getElementById('ln').value = '1729')")
        return then
    monkeypatch.setattr(Applier, "_before_press", writes)
    r, did, _ = apply(srv)
    assert r.status == "ready" and did["sent"] == 0, (r.reason, did)
    assert any("1729" in line for line in r.look_at), r.look_at


def test_claudes_submit_waits_on_what_a_job_stopped_midway_holds(srv, monkeypatch):
    """settings.submit_mode auto for the system: a job the desk stopped part way, with something found on a page of it,
    isn't Claude's to send unasked, though its card lists nothing yet (Run.look_at is the review page's)."""
    from job_apply import desk
    from job_apply.review_check import Look

    job = srv.add_job(url=fixture_url("site/last-press.html"), title="Technician", company="Example Fab")["job"]
    monkeypatch.setattr(srv, "_submit_policy", lambda ats: "auto")

    async def go():
        applier = Applier(srv)
        r = applier.runs[job["id"]] = pipeline.Run(job["id"])
        r.went_in.over.looks[("0", "sms")] = Look("consent", label="Texts", why="texts or calls")
        monkeypatch.setattr(desk, "_desk", type("D", (), {"applier": applier})())
        await srv.open_application(job_id=job["id"])
        return await srv.submit_application(job_id=job["id"])
    out = run(go())
    assert out["submitted"] is False and "isn't the person's or their profile's" in out["reason"], out

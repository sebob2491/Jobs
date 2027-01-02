"""What changes while an application waits on the person, before the desk sends it by itself: an answer they put right
in their profile or on the Your answers page after it went in, one they put in the desk's browser window themselves, and
what a restart of the desk forgets. On answers.html, whose second step asks what only the person can answer."""

import asyncio
import json

import pytest
import yaml

from job_apply import config, pipeline
from job_apply.pipeline import Applier

from conftest import fixture_url, site_keeps, stored
from test_pipeline import listening, run, state, until

pytestmark = pytest.mark.usefixtures("quick")


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    monkeypatch.setattr(pipeline, "CORRECTIONS_WAIT", 20)  # (a busy test machine's reads)


async def stopped(applier, r):
    """The job stopped, and its pass over: what the stop's page held is kept."""
    await until(lambda: r.status not in ("queued", "running") and r.job_id not in applier._slots, about=state(r))


def waits(srv, query="", then=(), stop="questions"):
    """An application on answers.html with Submit for me on, that stops at its question. `then`: what the person does
    at each stop, in turn (coroutines on the applier and the run). The run as it ended, and what was sent."""
    job = srv.add_job(url=fixture_url("site/answers.html") + (f"?{query}" if query else ""), title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def go():
        tab = await srv.browser.page()
        await tab.goto(fixture_url("site/answers.html"))
        await tab.evaluate("localStorage.clear()")
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await stopped(applier, r)
            assert r.code == stop, (r.code, r.reason, r.log)
            for act in then:
                await act(applier, r)
                await stopped(applier, r)
            return r, json.loads((await stored(r)).get("sent") or "null")
        finally:
            await applier.stop()
    return run(go())


def profile(home, change):
    path = home / "profile.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


async def answer(applier, r):
    """The question answered on its card, as the desk's page sends it (Desk.answer_view hears the browser first)."""
    [q] = [q for q in r.questions if "locker" in q["label"].lower()]
    await applier.hear(r.job_id)
    r.once[pipeline.question_key(q["label"])] = "The north one"
    applier.resume(r.job_id)


async def carry_on(applier, r):
    await applier.hear(r.job_id)
    await applier.corrections(r.job_id)
    applier.resume(r.job_id)


def put(section, key, value):
    return lambda data: data.setdefault(section, {}).update({key: value})


@pytest.mark.parametrize("change, said", [
    (put("work_authorization", "requires_sponsorship", True), "\u201cNo\u201d, from before you changed it; your "
     "answer is now \u201cYes\u201d"),
    (put("work_authorization", "authorized_to_work", False), "\u201cYes\u201d, from before you changed it"),
    (put("preferences", "willing_to_relocate", True), "\u201cNo\u201d, from before you changed it"),
    (put("personal", "phone", "602-555-0199"), "\u201cPhone Number\u201d"),
    (lambda data: data["personal"].pop("phone"), "which you've since taken out of your profile"),
], ids=["sponsorship", "authorized", "relocate", "phone", "phone-gone"])
def test_an_answer_put_right_after_it_went_in_is_looked_at(srv, job_apply_home, change, said):
    async def then(applier, r):
        profile(job_apply_home, change)
        await answer(applier, r)
    r, sent = waits(srv, then=[then])
    assert r.status == "ready" and sent is None, (r.reason, r.log)
    assert len(r.look_at) == 1 and said in r.look_at[0], r.look_at
    assert r.look_kinds == ["forgotten" if "taken out" in said else "profile"] and "look_kinds" not in r.public()


@pytest.mark.parametrize("change", [
    put("preferences", "willing_to_travel", "No"), put("settings", "accept_cookies", True),
    lambda data: data["work_history"][0].update(start="2021-04"),
    lambda data: data["education_history"][0].update(degree="Bachelor of Science in Electrical Engineering")],
    ids=["not-asked-here", "a-setting", "a-date-not-asked", "a-degree-in-full"])
def test_a_change_no_box_of_it_shows_holds_nothing(srv, job_apply_home, change):
    async def then(applier, r):
        profile(job_apply_home, change)
        await answer(applier, r)
    r, sent = waits(srv, then=[then])
    assert r.status == "submitted" and sent["sp"] == "No", (r.reason, r.look_at, r.log)


@pytest.mark.parametrize("new", [True, False])
def test_a_resume_saved_again_after_it_went_up_is_looked_at(srv, job_apply_home, new):
    async def then(applier, r):
        if new:
            (job_apply_home / "resume.pdf").write_bytes(b"%PDF-1.4\n% the new resume\n")
        await answer(applier, r)
    r, sent = waits(srv, "file", then=[then])
    assert (r.status, sent is None) == (("ready", True) if new else ("submitted", False)), (r.reason, r.look_at)
    if new:
        assert len(r.look_at) == 1 and "as it was before you changed that file" in r.look_at[0], r.look_at


@pytest.mark.parametrize("kind", ["changed", "forgotten", "left"])
def test_a_remembered_answer_changed_since_is_looked_at(srv, job_apply_home, kind):
    config.save_answer("Years of welding", "12")

    async def then(applier, r):
        [kept] = [a for a in config.remembered_answers() if "welding" in str(a).lower()]
        if kind == "changed":
            config.change_answer(kept["id"], "8")
        elif kind == "forgotten":
            config.forget_answer(kept["id"])
        await answer(applier, r)
    r, sent = waits(srv, "years", then=[then])
    assert (r.status == "submitted") == (kind == "left") and (sent is None) == (kind != "left"), (r.reason, r.look_at)
    if kind != "left":
        assert ("answer is now \u201c8\u201d" if kind == "changed" else "taken out of your profile or the desk's "
                "remembered answers") in r.look_at[0], r.look_at


def test_the_profile_put_right_to_what_the_box_shows_is_nothing_more_to_look_at(srv, job_apply_home):
    """"Years of welding" shows the site's 12, nobody's: remembered as the person's answer since, it's theirs."""
    async def then(applier, r):
        config.save_answer("Years of welding", "12")
        await answer(applier, r)
    r, sent = waits(srv, "years", then=[then])
    assert r.status == "submitted" and sent["weld"] == "12", (r.reason, r.look_at)


@pytest.mark.parametrize("query, held", [("keeps1", True), ("", False)])
def test_an_application_filled_afresh_after_the_correction_goes(srv, job_apply_home, query, held):
    """The tab closed after the phone was put right: a site that starts over is filled with the new one, and goes; one
    that kept the old one is held, unless the desk put it right there."""
    async def then(applier, r):
        profile(job_apply_home, put("personal", "phone", "602-555-0199"))
        await site_keeps(applier.srv, await stored(r))
        await r.page.context.new_page()
        await r.page.close()
        await answer(applier, r)
    job = srv.add_job(url=fixture_url("site/answers.html") + (f"?{query}" if query else ""), title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def go():
        tab = await srv.browser.page()
        await tab.goto(fixture_url("site/answers.html"))
        await tab.evaluate("localStorage.clear()")
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await stopped(applier, r)
            await then(applier, r)
            await stopped(applier, r)
            return r, json.loads(await r.page.evaluate("localStorage.getItem('sent')") or "null")
        finally:
            await applier.stop()
    r, sent = run(go())
    if sent is None:
        assert held and r.status == "ready" and "602-555-0199" in " ".join(r.look_at), (r.reason, r.look_at)
    else:
        assert "602" in sent["ph"] and "0199" in sent["ph"], sent


async def picks_it(applier, r):
    """Their pick from the site's own list, a while after they opened it: the site's script writes the box."""
    await listening(r)
    await r.page.click("#open")
    await asyncio.sleep(1.2)
    await r.page.click(".o >> nth=0")
    await carry_on(applier, r)


def test_what_the_person_picks_from_a_sites_own_list_is_theirs(srv):
    r, sent = waits(srv, "list", then=[picks_it])
    assert r.status == "submitted" and sent["locker"] == "The north one", (r.reason, r.look_at, r.log)


def test_a_box_that_changed_with_no_act_of_theirs_isnt(srv):
    async def by_itself(applier, r):
        await r.page.evaluate("document.getElementById('locker').value = 'The north one'")
        await carry_on(applier, r)
    r, sent = waits(srv, "", then=[by_itself])
    assert r.status == "ready" and sent is None and "isn't from your profile" in r.look_at[0], (r.reason, r.look_at)


def test_another_answer_than_their_profiles_told_from_the_page_alone_is_still_said(srv, monkeypatch):
    """(a site that writes over what went in while they're at work in the tab: never taken for theirs)"""
    before = Applier._before_press

    async def writes(self, run, ps, lap):
        out = await before(self, run, ps, lap)
        if await run.page.evaluate("!!document.getElementById('sp')"):
            await run.page.evaluate("document.getElementById('sp').value = 'Yes'")
        return out
    monkeypatch.setattr(Applier, "_before_press", writes)
    r, sent = waits(srv, "list", then=[picks_it])
    assert r.status == "ready" and sent is None and "\u201cYes\u201d" in r.look_at[0], (r.reason, r.look_at)


def test_a_file_the_person_puts_up_themselves_is_theirs(srv, job_apply_home, tmp_path):
    """The desk's own stop asks them to: the profile names no resume."""
    profile(job_apply_home, lambda data: data["documents"].pop("resume"))
    mine = tmp_path / "ASU transcript.pdf"
    mine.write_bytes(b"%PDF-1.4\n% mine\n")

    async def attach(applier, r):
        await r.page.mouse.click(300, 5)
        await r.page.set_input_files("#cv", str(mine))
        await carry_on(applier, r)
    r, sent = waits(srv, "file", then=[attach, answer], stop="profile_gap")
    assert r.status == "submitted" and sent["cv"] == mine.name, (r.code, r.reason, r.look_at)


def test_a_box_the_held_card_named_and_they_put_right_is_theirs(srv):
    """The card said "Years of welding" shows the site's 12: they go back to that page, type 8, and Carry on."""
    async def back(applier, r):
        assert r.status == "ready" and "\u201c12\u201d" in r.look_at[0], (r.reason, r.look_at)
        await listening(r)
        await r.page.evaluate("show('My Information')")
        await r.page.fill("#weld", "")
        await r.page.click("#weld")
        await r.page.keyboard.type("8")
        await carry_on(applier, r)
    r, sent = waits(srv, "years", then=[answer, back])
    assert r.status == "submitted" and sent["weld"] == "8", (r.reason, r.look_at, r.log)


@pytest.mark.parametrize("card", [True, False])
def test_what_was_found_before_a_restart_still_holds_it(srv, card):
    """The site goes on from the step it had reached, and never shows the page with its 12 again. `card`: the job's card
    came back with the desk; else it had failed, and the person queued it again."""
    job = srv.add_job(url=fixture_url("site/answers.html") + "?years&keeps", title="Technician",
                      company="Example Fab")["job"]

    async def go():
        tab = await srv.browser.page()
        await tab.goto(fixture_url("site/answers.html"))
        await tab.evaluate("localStorage.clear()")
        first = Applier(srv)
        first.auto_submit = True
        first.start()
        try:
            r = first.enqueue(job["id"], submit=True)
            await stopped(first, r)
            assert r.code == "questions", (r.reason, r.log)
            kept = await stored(r)
            assert kept["at"] == "Questions", kept
        finally:
            await first.stop()
        await site_keeps(srv, kept)
        again = Applier(srv)
        again.auto_submit = True
        if card:
            again.runs[job["id"]] = pipeline.Run(job["id"], "Technician", "Example Fab", status="needs_you",
                                                 need="restarted", code="restarted", left_at_restart=True, started=True)
        again.start()
        try:
            r = again.enqueue(job["id"], submit=True)
            await stopped(again, r)
            await answer(again, r)
            await stopped(again, r)
            return r, await r.page.evaluate("localStorage.getItem('sent')")
        finally:
            await again.stop()
    r, sent = run(go())
    assert r.status == "ready" and sent is None, (r.reason, r.log)
    assert "there may be pages before it" in " ".join(r.look_at) and pipeline.READY_SOURCED not in r.reason, r.look_at

"""The look over an application before the desk sends it by itself (pipeline_sending.py, review_check.py): with "Submit
for me" on, an application whose every answer is the profile's or the person's goes; one with anything else on it waits,
saying what to look at, for the person's own Submit, which nothing here holds back."""

import asyncio
import logging

import pytest
from types import SimpleNamespace

from job_apply import config, pipeline
from job_apply.pipeline import Applier

from conftest import fixture_url, site_keeps, stored
from test_pipeline import kept_resume_run, listening, run, state, until

pytestmark = pytest.mark.usefixtures("quick")


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    monkeypatch.setattr(pipeline, "CORRECTIONS_WAIT", 20)  # (a busy test machine's reads)


def look_over_run(srv, query, submit=True, then=None, page="site/look-over.html"):
    """An application on look-over.html (`query`: what's on it), with "Submit for me" as `submit` says. `then`: what the
    person does once it stops (a coroutine on the applier and the run), before it's looked at again. `page`: another
    page the job begins at. The run as it first stopped (its status, its card's words, what it said to look at), the
    run, and how often it was sent."""
    job = srv.add_job(url=fixture_url(page) + (f"?{query}" if query else ""), title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = submit

    async def sent(r):
        return int(await r.page.evaluate("localStorage.getItem('sent')") or 0)

    async def go():
        applier.start()
        try:
            await (await srv.browser.page()).goto(fixture_url("site/look-over.html"))
            await srv.browser.current_tab.evaluate("localStorage.clear()")
            r = applier.enqueue(job["id"], submit=submit)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            first = {"status": r.status, "reason": r.reason, "code": r.code, "look_at": list(r.look_at),
                     "card": r.public().get("look_at"), "sent": await sent(r)}
            if then is not None:
                await then(applier, r)
                await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return first, r, await sent(r)
        finally:
            await applier.stop()

    return run(go())


async def press_submit(applier, r):
    applier.submit_now(r.job_id)


def test_an_application_whose_every_answer_is_the_profiles_is_sent_by_submit_for_me(srv):
    first, r, sent = look_over_run(srv, "")
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)
    assert r.look_at == [] and "looked over where its required answers came from: your profile, or you" in r.log


@pytest.mark.parametrize("query, words", [
    ("kept", "on \u201cMy Information\u201d, \u201cYears of welding\u201d showed \u201c12\u201d, which isn't from your "
     "profile or an answer you gave the desk"),
    ("name", "on \u201cMy Information\u201d, \u201cLast Name\u201d showed \u201c1729\u201d; your profile's answer is "
     "\u201cRivera\u201d"),
    ("texts", "was already ticked on the page, not by the desk"),
    ("applying", "applying agrees to more: \u201cBy submitting, you agree to be contacted by text message"),
    ("degree", "beside Arizona State University the review page showed a master degree"),
    ("noname", "your name isn't on any page of it the desk saw"),
    ("noresume", "it asks for a resume, and none went in"),
    ("standin", "its application system is down and this form only stands in for it"),
])
def test_one_thing_to_look_at_leaves_the_application_for_the_persons_submit(srv, query, words):
    """Each alone holds what Submit for me would send, said on its card, and the person's own Submit sends it."""
    first, r, sent = look_over_run(srv, query, then=press_submit)
    assert (first["status"], first["sent"]) == ("ready", 0), (first, r.log)
    assert len(first["look_at"]) == 1 and words in first["look_at"][0], first
    assert first["card"] == first["look_at"], first
    assert first["reason"].endswith(" Submit for me left it for you: 1 thing on it is for you to look at first."), first
    assert pipeline.READY_CHECKED in first["reason"] and pipeline.READY_SOURCED not in first["reason"], first
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)
    # (the log says what kind of thing and which box, never an answer)
    [line] = [line for line in r.log if line.startswith("to look at before it's sent: ")]
    assert "1729" not in line and "\u201c12\u201d" not in line, line


@pytest.mark.parametrize("words, asked", [("emergency", ["Name *", "Phone *"]), ("consent", ["Name *", "Phone *"]),
                                          ("accordion", ["Name *", "Phone *"]), ("named", ["Phone *"]),
                                          ("asides", ["Phone Number *"]), ("plain", ["Phone *"]),
                                          ("theirs", ["LinkedIn *"])])
def test_who_to_ring_in_an_emergency_is_asked_and_never_the_applicant(srv, words, asked):
    """The applicant's own name and phone went in there, and out with Submit for me: they're the profile's."""
    first, r, sent = look_over_run(srv, words)
    assert (first["status"], first["code"], sent) == ("needs_you", "questions", 0), (first, r.log)
    assert [q["label"] for q in r.questions] == asked, r.questions


def test_the_applicants_own_name_after_plain_references_is_still_filled_and_sent(srv):
    first, r, sent = look_over_run(srv, "closing")
    assert (first["status"], sent) == ("submitted", 1), (first, r.log, r.questions)


def test_the_answers_it_says_stay_on_the_card(srv, job_apply_home):
    """What a box shows and what the profile says stand on the card alone: not in the job's log, the desk's history, a
    problem report, a note for the public issue, nor a phone alert with details."""
    out = {}

    async def everywhere(applier, r):
        from job_apply import history, phone, report

        job, hide = srv.tracker().get(r.job_id), Applier._report_hidden(r)
        built = report.build(job, r, hide=hide)
        await until(lambda: history.history_path().is_file(), about="the run's history")  # (written as its slot ends)
        out.update(log="\n".join(r.log), history=history.history_path().read_text(encoding="utf-8"),
                   report=built["preview"], issue=built["issue_url"], note=report.note(job, r, hide=hide),
                   phone=phone.PhoneAlerts.message(list(phone.PhoneAlerts(applier, srv.tracker).due().values()), True))
        applier.submit_now(r.job_id)

    first, r, sent = look_over_run(srv, "name", then=everywhere)
    assert "\u201c1729\u201d" in first["look_at"][0] and "\u201cRivera\u201d" in first["look_at"][0], first
    assert "ready for your Submit" in out["phone"] and "reached the review page" in out["report"], out
    for where, said in out.items():
        assert "1729" not in said and "Rivera" not in said, (where, said)


def test_a_way_in_still_on_a_short_page_is_a_thing_to_look_at(srv):
    """The nightly of Dec 23: eight postings' sign-up boxes were taken for their applications, each with its Apply Now
    still on the page. A page like that is held for the person, never a one-page form with the posting's Apply above
    it (Axon's 22 boxes), one whose Apply is its own Submit (Amkor's), or a link that only scrolls to the form."""
    def page(boxes, **apply):
        return {"fields": [{"id": str(n), "kind": "text", "label": f"Question {n}"} for n in range(boxes)],
                "actions": [{"id": "a", "text": "Apply Now", **apply},
                            {"id": "s", "text": "Submit", "is_submit": True}]}

    assert pipeline._way_in_left(page(1)) == pipeline._way_in_left(page(3)) == "Apply Now"
    assert not pipeline._way_in_left(page(4)) and not pipeline._way_in_left(page(1, is_submit=True))
    assert not pipeline._way_in_left(page(1, same_page=True)) and not pipeline._way_in_left(page(0, disabled=True))
    first, r, _ = look_over_run(srv, "posting")
    assert (first["status"], first["sent"], first["look_at"]) == ("ready", 0, [
        "\u201cApply Now\u201d is still on the page, so it may be the job's posting, not your application"]), \
        (first, r.log)


def test_the_ready_card_says_so_without_submit_for_me_too(srv):
    first, r, sent = look_over_run(srv, "kept", submit=False)
    assert (first["status"], sent) == ("ready", 0) and len(first["look_at"]) == 1, (first, r.log)
    assert first["reason"].endswith(" press Submit. 1 thing on it is for you to look at first."), first
    first, r, sent = look_over_run(srv, "", submit=False)
    assert (first["status"], first["look_at"], sent) == ("ready", [], 0), (first, r.log)
    assert first["reason"].startswith(f"Filled and waiting on the review page. {pipeline.READY_CHECKED} "
                                      f"{pipeline.READY_SOURCED}"), first


def test_an_answer_given_on_the_card_is_the_persons_and_the_application_goes(srv):
    async def answer(applier, r):
        [q] = r.questions
        r.once[pipeline.question_key(q["label"])] = "The north one"  # (as the desk's card gives it)
        applier.resume(r.job_id)

    first, r, sent = look_over_run(srv, "ask", then=answer)
    assert (first["status"], first["code"]) == ("needs_you", "questions"), first
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.look_at, r.log)


@pytest.mark.parametrize("query, words", [
    ("ask&writes", ""),
    ("ask&swaps", "on \u201cMy Information\u201d, \u201cWhich locker room do you want\u201d showed \u201cThe south "
     "one\u201d, not the \u201cThe north one\u201d that went in"),
])
def test_a_site_may_write_an_answer_its_own_way_but_not_put_another_in_its_place(srv, query, words):
    """An answer given on the card that the site writes its own way as it takes it ("The north one, building 2") is
    still the person's; one the site puts another in the place of at once is said, with the answer that went in."""
    async def answer(applier, r):
        await answer_on_the_card(applier, r)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))

    first, r, sent = look_over_run(srv, query, then=answer)
    assert (first["status"], first["code"]) == ("needs_you", "questions"), first
    assert (r.status, sent, r.look_at) == (("ready", 0, [words]) if words else ("submitted", 1, [])), (r.reason, r.log)


def test_a_card_with_many_things_to_look_at_says_how_many_and_lists_them_all(srv):
    """The count in the card's words is the list's own, however many there are."""
    from job_apply.review_check import Look

    job = srv.add_job(url="https://example.com/jobs/1", title="Technician", company="Example Fab")["job"]
    applier, said = Applier(srv), {}
    for n in (0, 1, 8, 10):
        r = pipeline.Run(job["id"], "Technician", "Example Fab")
        r.look_at = pipeline.lines_said([Look("no_source", f"Question {i}", "12") for i in range(n)], "Review")
        applier._call_ready(r, {"title": "Review", "fields": []}, False)
        said[n] = (len(r.look_at), r.reason.partition("then press Submit.")[2])
    assert said == {0: (0, ""), 1: (1, " 1 thing on it is for you to look at first."),
                    8: (8, " 8 things on it are for you to look at first."),
                    10: (10, " 10 things on it are for you to look at first.")}, said


@pytest.mark.parametrize("query, words", [
    ("noresume", "it asks for a resume, and none went in"), ("noname", "your name isn't on any page"),
    ("degree", "a master degree"), ("applying", "applying agrees to more")])
def test_what_concerns_the_whole_application_is_said_before_its_boxes(srv, query, words):
    """The second review: past eight things the last were left off the card, and those were always the ones about the
    whole application (no resume on it, no name, another degree, texts agreed to by applying)."""
    first, r, sent = look_over_run(srv, f"many&{query}", then=press_submit)
    assert (first["status"], first["sent"], len(first["look_at"])) == ("ready", 0, 10), (first, r.log)
    assert words in first["look_at"][0], first["look_at"]
    assert "10 things on it are for you to look at first." in first["reason"], first
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)


def test_one_wrong_answer_shown_on_two_pages_is_one_thing_to_look_at(srv):
    """A last name the site wrote as 1729 on its first page and shows again in a box of the review page: said once, on
    the page the job waits on, where the person can put it right."""
    first, r, sent = look_over_run(srv, "name&late")
    assert (r.status, sent, len(r.look_at)) == ("ready", 0, 1), (r.look_at, r.log)
    assert not r.look_at[0].startswith("on ") and "\u201c1729\u201d" in r.look_at[0], r.look_at


def test_submit_for_me_left_it_is_said_once(srv):
    """A saved draft whose answers were changed, or kept answers, and something to look at besides: one sentence says
    why Submit for me left it."""
    job = srv.add_job(url="https://example.com/jobs/1", title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)
    for what in ({"draft_changed": True}, {"kept_unchecked": True}, {}):
        r = pipeline.Run(job["id"], "Technician", "Example Fab", look_at=["it asks for a resume, and none went in"])
        for name, value in what.items():
            setattr(r, name, value)
        applier._call_ready(r, {"title": "Review", "fields": []}, True)
        assert r.reason.count("Submit for me left it for you") == 1, (what, r.reason)
        assert r.reason.endswith("1 thing on it is for you to look at first."), (what, r.reason)


@pytest.mark.parametrize("declined", [False, True])
def test_a_no_the_desk_gave_to_a_sign_up_is_said_as_the_desks(srv, declined):
    """The one answer that's neither the profile's nor the person's (settings.decline_sign_ups): the card and the log
    never call every required answer theirs where the desk gave one."""
    first, r, sent = look_over_run(srv, "signup" if declined else "", submit=False)
    assert (first["status"], first["look_at"]) == ("ready", []), (first, r.log)
    assert (pipeline.READY_SOURCED in first["reason"], pipeline.READY_DECLINED in first["reason"]) \
        == (not declined, declined), first
    [line] = [line for line in r.log if line.startswith("looked over where its required answers came from: ")]
    desks = ", but for the No the desk gave to a sign-up" if declined else ""
    assert line.endswith(f"your profile, or you{desks}"), line


def test_a_page_that_cant_be_looked_over_is_a_thing_to_look_at(srv, monkeypatch, caplog):
    """Whatever goes wrong in the look itself, nothing is sent by the desk on it."""
    from job_apply import pipeline_sending

    def broken(*a, **kw):
        raise RuntimeError("made up")

    monkeypatch.setattr(pipeline_sending, "boxes", broken)
    with caplog.at_level(logging.WARNING):
        first, r, sent = look_over_run(srv, "", then=press_submit)
    assert (first["status"], first["sent"]) == ("ready", 0) and any(
        "couldn't read this page back" in said for said in first["look_at"]), (first, r.log)
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)
    assert "wasn't looked over" in caplog.text


def test_a_resume_the_site_kept_is_a_thing_to_look_at(srv):
    """With no resume tailored for the job, one the account kept from before stays (test_pipeline's
    test_a_resume_kept_from_before_stays_with_none_tailored_for_the_job): an old one is never sent by itself."""
    r, counted = kept_resume_run(srv, "", tailored=None, auto_submit=True)
    assert r.status == "ready" and any("a file the site kept from before" in said for said in r.look_at), (
        r.status, r.look_at, r.log)


def test_what_the_person_changed_by_hand_in_the_window_is_theirs(srv):
    """A box they changed at a stop, before Carry on: heard as theirs (Browser.mark_touches), so it's not a thing to
    look at."""
    async def by_hand(applier, r):
        await listening(r)
        await r.page.click("#ln")
        await r.page.keyboard.press("Control+a")
        await r.page.keyboard.type("Rivera-Diaz")
        await r.page.click("#locker")
        await r.page.keyboard.type("The north one")
        await asyncio.sleep(0.3)
        await applier.corrections(r.job_id)
        applier.resume(r.job_id)

    first, r, sent = look_over_run(srv, "ask", then=by_hand)
    assert (first["status"], first["code"]) == ("needs_you", "questions"), first
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.look_at, r.log)


async def answer_on_the_card(applier, r):
    """The one question asked, answered as the desk's card gives it."""
    [q] = r.questions
    r.once[pipeline.question_key(q["label"])] = "The north one"
    applier.resume(r.job_id)


def test_a_box_the_site_changes_as_its_about_to_be_sent_holds_it(srv, monkeypatch):
    """The review of the sending check: a site that reads the resume late writes over a box after the look and before
    the press. Looked over once more right before the press: nothing is sent, and the person's own Submit still goes."""
    press = Applier._submit

    async def later(self, run, by_person=True, **more):
        if not by_person:
            await run.page.evaluate("document.getElementById('ln').value = '1729'")
        return await press(self, run, by_person, **more)

    monkeypatch.setattr(Applier, "_submit", later)
    first, r, sent = look_over_run(srv, "late", then=press_submit)
    assert (first["status"], first["code"], first["sent"]) == ("ready", "", 0), (first, r.log)
    assert first["look_at"] == [
        "\u201cLast Name\u201d showed \u201c1729\u201d; your profile's answer is \u201cRivera\u201d"], first
    assert "Submit for me left it for you: 1 thing on it is for you to look at first." in first["reason"], first
    assert any(line.startswith("not sent, to look at first: ") and "1729" not in line for line in r.log), r.log
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)
    assert look_over_run(srv, "late&again", submit=False)[0]["look_at"] == []  # (the same page with no such change)


@pytest.mark.parametrize("query, words", [
    ("draft&bar", "\u201cMy Information\u201d was already filled in when the desk got there, so it hasn't looked at "
     "it"),
    ("draft", "the site opened this application at \u201cQuestions\u201d, so there may be pages before it that the "
     "desk hasn't looked at"),
    # (the site gone back to its posting once the first page was filled in, as a session ends: Continue Application)
    ("extra&expires", "the site opened this application at \u201cQuestions\u201d, so there may be pages before it that "
     "the desk hasn't looked at"),
    ("extra&expires&bar", ""),
])
def test_a_draft_opened_past_its_first_page_is_left_for_the_person(srv, query, words):
    """The review of the sending check: a posting's "Continue Application" opens the draft at the step an earlier visit
    reached, and the pages before it (another name, a consent) were never looked at."""
    first, r, sent = look_over_run(srv, query, then=answer_on_the_card)
    assert (first["status"], first["code"]) == ("needs_you", "questions"), (first, r.log)
    assert any("kept this application from an earlier visit" in line for line in r.log), r.log
    assert (r.status, sent, r.look_at) == (("ready", 0, [words]) if words else ("submitted", 1, [])), (r.reason, r.log)


@pytest.mark.parametrize("heading, before, draft, missed", [
    ("Step 1 of 3: Your resume", [], False, False), ("Step 3 of 5: Questions", [], False, True),
    ("Step 2 of 3: Your resume", ["posting", "account"], False, False),
    ("Step 2 of 3: Questions", ["posting"], False, True),
    ("Step 3 of 4: Questions", ["account"], False, True), ("Step 2 of 3: Questions", ["account"], True, True),
    ("Step 2 of 3: Questions", ["application"], True, False), ("Questions", ["posting", "account"], False, False),
    ("Questions", ["application"], False, True), ("Questions", ["posting"], True, True),
])
def test_a_page_opened_past_those_the_desk_saw_is_left_for_the_person(srv, heading, before, draft, missed):
    """An application that opens at "Step 3 of 5" has more steps before it than the desk has looked at (the account's
    page may be one), and one that opens at a page with no number, in a draft or once some of it was filled, may
    have."""
    from job_apply.config import Profile

    r = pipeline.Run(1, "Technician", "Example Fab", draft=draft)
    for n, kind in enumerate([*before, "application"]):
        r.went_in.over.step(f"{kind} {n}", frozenset({str(n)}), {})
    Applier(srv)._first_page(r, {"headings": [heading], "fields": []}, Profile.load(), False, heading)
    assert r.went_in.over.opened_at == (heading if missed else "")


def test_two_steps_at_one_address_and_title_are_two_pages(srv):
    """The review of the sending check: a site that draws its next step in place, under the same title and heading, had
    the first step's things to look at dropped as the second was looked at."""
    first, r, sent = look_over_run(srv, "same&kept&kept2", then=answer_on_the_card)
    assert first["code"] == "questions", (first, r.log)
    assert (r.status, sent) == ("ready", 0), (r.reason, r.log)
    assert ["Years of welding" in r.look_at[0], "Years on a forklift" in r.look_at[1], len(r.look_at)] == [
        True, True, 2], r.look_at


def test_a_box_drawn_in_the_place_of_another_steps_keeps_both_looks():
    """A site may draw its next step's box in the same element (its id the same): the look at the first stays, and one
    at the same box again, on a page that has drawn more since, takes its place."""
    from job_apply.review_check import Look

    over = pipeline.LookedOver()
    over.put("0", {"a1": {"Years of welding"}}, {"a1": Look("no_source", "Years of welding", "12")}, [])
    over.put("1", {"a1": {"Years on a forklift"}}, {"a1": Look("no_source", "Years on a forklift", "9")}, [])
    assert [look.label for look in over.looks.values()] == ["Years of welding", "Years on a forklift"]
    over.put("2", {"a1": {"Years on a forklift"}, "a2": {"City"}}, {}, [])  # (that box put right since)
    assert [look.label for look in over.looks.values()] == ["Years of welding"]


@pytest.mark.parametrize("query, held", [("jobagrees", True), ("jobalerts", False), ("job", False)])
def test_what_a_postings_words_say_applying_agrees_to_is_looked_at(srv, query, held):
    """The review of the sending check: a posting that says applying agrees to texts (Dollar Tree's), gone on from by
    its Apply Now, was never looked at. A job alerts box's own words there are about that box alone."""
    first, r, sent = look_over_run(srv, query)
    if held:
        assert (first["status"], sent) == ("ready", 0) and first["look_at"] == [
            "on \u201cTechnician\u201d, the page said applying agrees to more: \u201cBy applying, you agree to receive "
            "text messages about this and other jobs.\u201d"], (first, r.log)
    else:
        assert (r.status, sent, r.look_at) == ("submitted", 1, []), (r.reason, r.look_at, r.log)


@pytest.mark.parametrize("query, held", [("texts&then=look-over.html", True), ("then=look-over.html", False)])
def test_a_box_the_site_ticked_on_its_account_page_is_looked_at(srv, monkeypatch, job_apply_home, query, held):
    """The review of the sending check: UKG's Create Account came with a box for text messages ticked, and the desk made
    the account with it on. The box stays as the site has it, and the application waits for the person."""
    from test_pipeline import manage_accounts, saved_password

    saved_password(monkeypatch)
    manage_accounts(job_apply_home)
    first, r, sent = look_over_run(srv, query, page="site/create-account.html")
    assert any(line.startswith("created your account on") for line in r.log), r.log
    if held:
        assert (first["status"], sent) == ("ready", 0) and len(first["look_at"]) == 1, (first, r.log)
        assert first["look_at"][0].startswith(
            "on \u201cCreate Account\u201d, \u201cText me about future openings\u201d was already ticked on the "
            "page, not by the desk"), first
    else:
        assert (r.status, sent) == ("submitted", 1), (r.reason, r.look_at, r.log)


def test_a_page_too_long_to_read_whole_is_a_thing_to_look_at(srv, monkeypatch):
    """What it says past the words read (a consent given by applying) can't be known: never sent on a part of it."""
    from job_apply import pipeline_sending

    monkeypatch.setattr(pipeline_sending, "WORDS_READ", 60)
    first, r, sent = look_over_run(srv, "")
    assert (first["status"], sent) == ("ready", 0), (first, r.log)
    assert any("the desk couldn't read this page back" in said for said in first["look_at"]), first


def test_every_word_of_a_page_is_read_or_its_an_error(srv, monkeypatch):
    """Browser.all_words, for a look that mustn't miss any: a frame's words with the page's, and a frame whose words
    don't come raises, where visible_text leaves it out."""
    from job_apply import browser

    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/look-over.html"))
        await page.evaluate("""() => new Promise((done) => {
          const f = document.createElement('iframe'); f.onload = done;
          f.srcdoc = '<p>By applying you agree to texts</p>'; document.body.append(f); })""")
        whole = await srv.browser.all_words(10_000)
        with monkeypatch.context() as m:
            for name in ("VISIBLE_TEXT_JS", "ALL_WORDS_JS"):
                m.setattr(browser, name, "() => { if (window !== window.top) throw new Error('made up'); "
                          "return document.body.innerText; }")
            part = await srv.browser.visible_text(10_000)
            with pytest.raises(browser.PlaywrightError):
                await srv.browser.all_words(10_000)
        return whole, part

    whole, part = run(go())
    assert "My Information" in whole and "By applying you agree to texts" in whole, whole
    assert "My Information" in part and "By applying you agree to texts" not in part, part


def test_a_profile_changed_while_its_filled_is_a_thing_to_look_at(srv, job_apply_home):
    """The review of the sending check: a phone number put right in the profile while the job waited on the person,
    after the page with the old one was passed. A setting changed since is no such change."""
    import yaml

    def change(**kw):
        path = job_apply_home / "profile.yaml"
        profile = yaml.safe_load(path.read_text(encoding="utf-8"))
        for part, values in kw.items():
            profile.setdefault(part, {}).update(values)
        path.write_text(yaml.safe_dump(profile), encoding="utf-8")

    async def then(applier, r):
        change(**changes)
        await answer_on_the_card(applier, r)

    changes = {"personal": {"phone": "602-555-0199"}}
    first, r, sent = look_over_run(srv, "extra", then=then)
    assert (r.status, sent) == ("ready", 0) and r.look_at == [
        "on \u201cMy Information\u201d, \u201cPhone Number\u201d showed \u201c480-555-0123\u201d, from before you "
        "changed it; your answer is now \u201c602-555-0199\u201d"], \
        (r.look_at, r.log)
    changes = {"settings": {"accept_cookies": True}}
    first, r, sent = look_over_run(srv, "extra&again", then=then)
    assert (r.status, sent) == ("submitted", 1), (r.look_at, r.log)


@pytest.mark.parametrize("query, at, held", [
    ("extra&resumes&kept", "Review", True), ("extra&resumes", "Review", False), ("extra&resumes", "Questions", False)])
def test_an_application_opened_again_at_a_later_step_keeps_what_was_seen_before(srv, query, at, held):
    """The review of the sending check: the tab closed while the job waited, and the site, which kept what was filled
    in, opens the application at a later step (`at`). The pages before it aren't drawn again: what was on them still
    holds the job, and with nothing on them it goes. The person's own answer, shown there from before, is still
    theirs."""
    async def closed(applier, r):
        await answer_on_the_card(applier, r)
        applier.auto_submit = False  # (so it waits on its review page)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        assert (r.status, bool(r.look_at)) == ("ready", held), (r.look_at, r.log)
        await site_keeps(srv, {**await stored(r), "at": at})
        await r.page.close()
        applier.auto_submit = True
        applier.resume(r.job_id)

    first, r, sent = look_over_run(srv, query, then=closed)
    assert first["code"] == "questions", (first, r.log)
    if held:
        assert (r.status, sent) == ("ready", 0) and len(r.look_at) == 1, (r.reason, r.look_at, r.log)
        assert "\u201cYears of welding\u201d showed \u201c12\u201d" in r.look_at[0], r.look_at
    else:
        assert (r.status, r.look_at) == ("submitted", []), (r.reason, r.look_at, r.log)


def looked(srv, *looks, ours=frozenset(), reads=(), **run_kw):
    """The things to look at after each of these looks at a page ((the page's data, its words, and _look_over's own
    arguments), ...), with a browser that shows just that. `ours`: the boxes the desk ticked on an account's page."""
    from types import SimpleNamespace

    said = []
    page = SimpleNamespace(words="")

    async def all_words(n):
        return page.words

    async def steps_bar():
        return []

    async def still_there(ids):
        return set()

    again = list(reads)  # (what the page reads as, each time it's read again; the last one stands)

    async def read_again():
        return again.pop(0) if len(again) > 1 else again[0]

    applier = Applier(SimpleNamespace(browser=SimpleNamespace(resume_headings={}, all_words=all_words,
                                                              steps_bar=steps_bar,
                                                              still_there=still_there, read_again=read_again),
                                      tracker=lambda: SimpleNamespace(get=lambda job_id: {})))
    r = pipeline.Run(1, "Technician", "Example Fab", **run_kw)
    r.went_in.over.ours |= ours

    async def go():
        for data, words, kw in looks:
            page.words = words
            await applier._look_over(r, {"url": "https://jobs.example.com/a", "title": "Page", **data}, **kw)
            said.append([look.code for look in r.went_in.over.looks.values()])

    run(go())
    return said


def test_what_the_desk_ticks_on_an_account_page_isnt_the_sites(srv):
    """A consent the site won't make the account without is ticked by the desk by the account's own rules, and the page
    looked at again (its error shown) has it on: as the page came, it wasn't. One on as the page came is the site's."""
    box = {"id": "a1", "kind": "checkbox", "label": "Consider me for other jobs and text me about them"}
    off, on = {"fields": [{**box, "value": False}]}, {"fields": [{**box, "value": True}]}
    twice = (off, "Create Account", {"page": "account"}), (on, "Create Account Error", {"page": "account"})
    assert looked(srv, *twice, ours={("a1", box["label"])}) == [[], []]
    assert looked(srv, *twice) == [[], ["consent"]]  # (the site ticked it as the page was filled)
    assert looked(srv, (on, "Create Account", {"page": "account"})) == [["consent"]]
    # (another box the site draws in the same element on its next step is its own)
    next_step = {"fields": [{**box, "label": "Text me about future openings", "value": True}], "title": "Next"}
    assert looked(srv, (off, "Create Account", {"page": "account"}), (next_step, "Contact", {"page": "account"})
                  ) == [[], ["consent"]]
    # (and a box there that agrees to nothing is the account's alone, where the application's own would be said)
    shown = {"fields": [{"id": "a2", "kind": "text", "label": "Years of welding", "required": True, "value": "12"}]}
    assert looked(srv, (shown, "Create Account", {"page": "account"})) == [[]]
    assert looked(srv, (shown, "Your work", {})) == [["no_source"]]


def test_a_box_being_asked_about_now_isnt_said_at_that_stop(srv):
    """The desk stops to ask the person about a box that shows a value of the site's: it's theirs to answer, and not one
    more thing to look at should they answer it in the window and go on by themselves."""
    data = {"fields": [{"id": "a1", "kind": "text", "label": "Years of welding", "required": True, "value": "12"}]}
    assert looked(srv, (data, "Questions", {}), (data, "Questions", {"asked": {"a1"}})) == [["no_source"], []]


def test_a_page_the_person_passes_by_hand_after_a_stop_keeps_what_was_on_it(srv):
    """Stopped on a page for a question, with a box on it the site filled: the person answers it in the window and goes
    on to the next page themselves. What was there is still said."""
    async def by_hand(applier, r):
        await r.page.fill("#locker", "The north one")
        await r.page.click("text=Save and Continue")
        applier.resume(r.job_id)

    first, r, sent = look_over_run(srv, "ask&kept", then=by_hand)
    assert first["code"] == "questions", (first, r.log)
    assert (r.status, sent) == ("ready", 0) and len(r.look_at) == 1 and "Years of welding" in r.look_at[0], \
        (r.look_at, r.log)


def test_a_loading_window_over_the_page_is_waited_for_and_one_that_stays_is_said(srv, monkeypatch):
    """SCREEN's page was looked over, and saved, with the site's "Loading, please wait" window over it (its reading of
    the resume), which may write over boxes after the look."""
    monkeypatch.setattr(pipeline, "LOADING_WAIT", 1)
    fields = [{"id": "a1", "kind": "text", "label": "Years of welding", "required": True, "value": ""}]
    over = {"fields": fields, "loading_window": True}
    written = {"fields": [{**fields[0], "value": "12"}]}  # (what the site wrote once it was done)
    look = (over, "Your application", {})
    assert looked(srv, look, reads=[over, written]) == [["no_source"]]
    assert looked(srv, look, reads=[over]) == [["loading"]]


def test_a_page_read_again_after_a_loading_window_has_its_rows_told_apart(srv, monkeypatch):
    """The look after that wait read the page without its rows (each box's own job or school), so the answer the person
    gave on the card for one job's row was looked for under another name, and said to be nobody's."""
    monkeypatch.setattr(pipeline, "LOADING_WAIT", 1)
    row = {"kind": "text", "required": True, "row": {"kind": "work", "n": 1}, "phenom": True}
    read = [{**row, "id": "1.0", "label": "Company*", "value": "Ann's Diner"},
            {**row, "id": "1.1", "label": "Reason for leaving*", "value": "Moved away"}]
    page = pipeline._rowed({"fields": read})
    once = {pipeline.once_key({}, f): f["value"] for f in page["fields"]}
    look = ({**page, "loading_window": True}, "Your application", {})
    assert looked(srv, look, reads=[{"fields": read}], once=once) == [[]]


def test_what_the_site_took_from_the_resume_and_folded_away_is_said(srv):
    words = ("Profile Information 5 5 total item(s) Tailor your profile with ease - import from your resume or input "
             "manually. Experience 1 1 item(s) Skills 3 3 item(s) Review my information")
    fields = [{"id": "a1", "kind": "text", "label": "Years of welding", "value": ""}]
    assert looked(srv, ({"fields": fields}, words, {})) == [["folded"]]
    assert looked(srv, ({"fields": fields}, words.replace("5 5 total", "0 0 total"), {})) == [[]]


def test_the_persons_yes_stays_theirs_when_a_heading_appears_after_it(srv):
    """The person answered a release Yes on the card, the site then drew a heading below it, and the box was said to
    be "already set on the page, not by the desk"."""
    async def answer(applier, r):
        [q] = r.questions
        r.once[pipeline.question_key(q["label"])] = "Yes"
        applier.resume(r.job_id)

    first, r, sent = look_over_run(srv, "waiver&grows", then=answer)
    assert first["code"] == "questions", (first, r.log)
    assert (r.status, sent, r.look_at) == ("submitted", 1, []), (r.reason, r.log)


@pytest.mark.parametrize("sure", [True, False])
def test_a_no_the_person_set_by_hand_is_theirs_however_it_was_told(srv, sure):
    """A No told from the page rather than heard for sure was said to be "not by you or the desk"."""
    box = {"id": "l", "kind": "radio_group", "label": "I certify that the information I have given is truthful",
           "options": ["Yes", "No"], "value": "No", "required": True}
    data = {"url": "https://jobs.example.com/a", "title": "P", "fields": [box]}
    applier = Applier(SimpleNamespace(tracker=lambda: SimpleNamespace(get=lambda job_id: {})))
    r = pipeline.Run(1, "Technician", "Example Fab")
    r.went_in.over.by_hand(pipeline._places_of(r, data)["l"], box, sure=sure, was="Yes")
    assert applier._boxes_over(r, data, config.Profile.load(), ()) == {}


def test_a_loading_window_that_stayed_once_is_not_waited_out_again(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "LOADING_WAIT", 1)
    applier, r, reads = Applier(srv), pipeline.Run(1), []

    async def read_again():
        reads.append(1)
        return {"loading_window": True}

    monkeypatch.setattr(srv.browser, "read_again", read_again)

    async def go():
        for _ in range(2):
            await applier._past_loading(r.went_in.over, {"loading_window": True})
            yield len(reads)

    async def counts():
        return [n async for n in go()]

    first, second = run(counts())
    assert first and second == first

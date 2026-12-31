"""Applications that may never have reached the employer (never_reached.py): until version 0.4.81 the desk took the job
alerts box beside a posting on Phenom's career sites for the application's review page, so the Submit pressed there only
signed the person up for job alerts. The desk's Home names those jobs, with Apply again and It went in. Made-up
employers, people and addresses only."""

import json
from pathlib import Path

import pytest
from conftest import browser_available, run
from test_desk import _client
from test_desk_home import _canned_desk, _on_canned_page
from test_desk_next import _desk_state

from job_apply import history, never_reached, pipeline
from job_apply.desk import Desk
from job_apply.pipeline import Run

SITE = "https://careers.fivestores.example/us/en"
POSTING = f"{SITE}/job/R00330632/Retail-Sales-Associate"
APPLY = f"{SITE}/apply?jobSeqNo=FIVEUSR00330632EXTERNALENUS&step=5&stepname=applicationReview"


def _job(srv, url: str = POSTING, status: str = "ready_to_submit", note: str = "", company: str = "Five Stores",
         title: str = "Retail Sales Associate") -> dict:
    job, _ = srv.tracker().upsert({"url": url, "title": title, "company": company})
    return srv.tracker().update(job["id"], status=status, note=note)


def _pressed(job: dict, url: str = POSTING, confirmed: bool = False, **more) -> Path:
    """A Submit the desk pressed for the job, as submit_application records it: the page it was on after the press."""
    folder = Path(job["folder"])
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / "submission.json"
    record.write_text(json.dumps({"url": url, "confirmed": confirmed, "errors": [], "text_excerpt": "",
                                  "at": "2026-12-20T10:00:00", **more}), encoding="utf-8")
    return record


def _line(job: dict, outcome: str, pages: int | None = 0, code: str = "") -> None:
    history.append({"job_id": job["id"], "company": job["company"], "title": job["title"], "outcome": outcome,
                    **({} if pages is None else {"pages": pages}), **({"code": code} if code else {})})


def _named(srv) -> list[int]:
    return [j["job_id"] for j in never_reached.found(srv.tracker())]


@pytest.mark.parametrize("url, own", [
    (POSTING, True),
    (f"{SITE}/job/R-512390", True),
    (f"{SITE}/job/JP-006484143/", True),
    ("https://careers.example.com/global/en/job/JR0047117/Cashier?utm_source=x", True),
    ("https://jobs.example.com/ca/fr_ca/job/12/Commis", True),
    (APPLY, False),
    (f"{SITE}/hvhapply?jobSeqNo=1", False),
    (f"{SITE}/search-results?keywords=cook", False),
    (f"{SITE}/job/R00330632/Retail-Sales-Associate/apply", False),
    ("https://five.wd1.myworkdayjobs.com/us/en/job/Phoenix/Cashier_R1", False),  # (another system's own address)
    ("https://five.wd1.myworkdayjobs.com/External/job/Phoenix-AZ/Cashier_R1", False),
    ("https://jobs.lever.co/five/0f3c", False),
    ("https://careers.example.com/en/job/phoenix/cashier/1/2", False),
    ("", False), (None, False), (7, False),
])
def test_a_postings_own_page_on_such_a_site(url, own):
    assert never_reached.own_page(url) is own


def test_a_submit_pressed_on_the_postings_own_page_is_named(srv):
    """The desk's record of its press says which page it was on. On the posting's own page it was the job alerts'
    Submit, whether the job was marked applied after it or still waits to be checked."""
    waiting, marked = _job(srv), _job(srv, f"{SITE}/job/R2/Cashier", "applied", title="Cashier")
    _pressed(waiting)
    _pressed(marked, f"{SITE}/job/R2/Cashier?utm_source=x")
    said = {j["job_id"]: j for j in never_reached.found(srv.tracker())}
    assert set(said) == {waiting["id"], marked["id"]}
    assert (said[marked["id"]]["title"], said[marked["id"]]["company"]) == ("Cashier", "Five Stores")


def test_a_submit_whose_page_confirmed_it_there_is_named_too(srv):
    """The sign-up's own "successfully submitted" reads as a confirmation: the page it was on says better."""
    job = _job(srv, status="applied")
    _pressed(job, confirmed=True)
    assert _named(srv) == [job["id"]]


@pytest.mark.parametrize("url, pressed_at", [
    (POSTING, APPLY),  # (the application's own page)
    (POSTING, f"{SITE}/applythankyou?jobSeqNo=1"),
    ("https://boards.greenhouse.io/five/jobs/123", "https://boards.greenhouse.io/five/jobs/123"),
    ("https://careers.example.com/jobs/123-cashier", "https://careers.example.com/jobs/123-cashier"),
])
def test_a_submit_pressed_where_an_application_is_isnt_named(srv, url, pressed_at):
    job = _job(srv, url, "applied")
    _pressed(job, pressed_at)
    assert _named(srv) == []


@pytest.mark.parametrize("page, named", [(POSTING, True), (APPLY, False)])
def test_a_record_that_says_which_page_the_button_was_on_is_taken_at_its_word(srv, page, named):
    """A press recorded since 0.4.82 keeps the page its button was on: a site that goes back to the posting once the
    application is sent isn't taken for the sign-up, nor the sign-up that goes on to a page of its own missed."""
    job = _job(srv, status="applied")
    _pressed(job, POSTING if page == APPLY else f"{SITE}/thank-you", page=page)
    assert _named(srv) == ([job["id"]] if named else [])


@pytest.mark.parametrize("pressed", ["pressed Submit; no confirmation showed", "submitted via Company site"])
def test_one_taken_on_again_since_the_press_isnt_named(srv, pressed):
    """Carried on after that press and filled again (to its real review page, say): its card says where it stands."""
    job = _job(srv, note="filled by the Job Desk")
    _pressed(job)
    srv.tracker().update(job["id"], note=pressed)
    assert _named(srv) == [job["id"]]
    srv.tracker().update(job["id"], status="in_progress", note="filled by the Job Desk")
    srv.tracker().update(job["id"], status="ready_to_submit", note="filled by the Job Desk")
    assert _named(srv) == []


def _passed(job: dict, outcome: str, pages: int = 0, code: str = "", version: str = "0.4.82") -> None:
    """A pass of this version at the job, as Applier._note_history notes it."""
    history.append({"job_id": job["id"], "outcome": outcome, "pages": pages, "version": version,
                    **({"code": code} if code else {})})


@pytest.mark.parametrize("outcome, pages, code, version, named", [
    ("ready", 4, "", "0.4.82", False),
    ("ready", 0, "", "0.4.82", False),  # (a form of one page)
    ("needs_you", 0, "your_submit", "0.4.82", False),
    ("ready", 4, "", "", False),  # (0.4.81, whose lines don't say their version: it pressed the form's steps)
    ("needs_you", 0, "bot_check", "0.4.82", True),  # (stopped before the form: it still never went)
])
def test_one_carried_on_from_its_card_is_named_only_while_its_form_wasnt_filled(srv, outcome, pages, code, version,
                                                                                named):
    """Carry on, on the restored card of one that waits for its Submit, writes no status of its own in the tracker (it
    is ready_to_submit throughout): what the history says of the pass settles it."""
    job = _job(srv, note="filled by the Job Desk")
    _pressed(job)
    srv.tracker().update(job["id"], note="pressed Submit; no confirmation showed")
    _line(job, "ready")
    assert _named(srv) == [job["id"]]
    _passed(job, outcome, pages, code, version)
    srv.tracker().update(job["id"], note="filled by the Job Desk")
    assert _named(srv) == ([job["id"]] if named else [])


def test_one_they_sent_themselves_after_a_stop_isnt_named(srv):
    """Carried on in this version, stopped at a bot check, and then marked "I submitted it myself": they sent the
    application's own form. The mark alone, with no pass since, says nothing new."""
    job, alone = _job(srv), _job(srv, f"{SITE}/job/R2/Cashier", title="Cashier")
    for one in (job, alone):
        _pressed(one, one["url"])
        _line(one, "ready")
    _passed(job, "needs_you", code="bot_check")
    for one in (job, alone):
        srv.tracker().update(one["id"], status="applied", note=never_reached.MARKED)
        history.append({"job_id": one["id"], "outcome": "marked_applied", "version": "0.4.82"})
    assert _named(srv) == [alone["id"]]


def test_the_notice_goes_once_the_card_filled_it_for_real_and_apply_again_is_refused(srv):
    """Named on Home while its card's Carry on fills the application for real and it's sent: gone from the notice at the
    next look, with no restart, and Apply again pressed on a page still showing it puts nothing back."""
    job = _job(srv, note="filled by the Job Desk")
    record = _pressed(job)
    desk = _desk(srv)
    assert [j["job_id"] for j in desk.state()["never_reached"]] == [job["id"]]
    _passed(job, "ready", 5)
    assert desk.state()["never_reached"] == []
    _pressed(job, f"{SITE}/applythankyou?jobSeqNo=1", confirmed=True, page=APPLY)
    srv.tracker().update(job["id"], status="applied", note="submitted via Company site")
    (status, body), = _post(desk, (f"/api/job/{job['id']}/apply_again", {}))
    assert status == 400 and "isn't one" in body["error"]
    assert srv.tracker().get(job["id"])["status"] == "applied" and record.exists() and not desk.applier.tasks


def test_a_mark_after_a_later_versions_pass_isnt_named(srv):
    """A pass the history says a later version made never took that box for the application: what the person then marked
    applied, they sent themselves. The mark itself, made in the later version, says nothing of the passes before."""
    old, new = (_job(srv, f"{SITE}/job/R{n}/Cashier", "applied", "marked applied in the Job Desk") for n in (7, 8))
    for job in (old, new):
        _line(job, "ready")
    history.append({"job_id": new["id"], "outcome": "needs_you", "code": "bot_check", "pages": 0, "version": "0.4.82"})
    for job in (old, new):
        history.append({"job_id": job["id"], "outcome": "marked_applied", "version": "0.4.82"})
    assert _named(srv) == [old["id"]]


def test_an_email_of_another_kind_is_no_proof(srv):
    """A job alert logged by mistake for it says nothing of the application."""
    job = _job(srv, status="applied")
    _pressed(job)
    srv.tracker().log_email(job["id"], "m-1", "other", "New jobs for you", "2026-12-21")
    assert _named(srv) == [job["id"]]


def test_claudes_list_of_jobs_says_so_too(srv):
    job, fine = _job(srv, status="applied"), _job(srv, "https://boards.greenhouse.io/five/jobs/1", "applied")
    _pressed(job)
    jobs = {j["id"]: j for j in srv.list_jobs()["jobs"]}
    assert jobs[job["id"]]["may_never_have_reached_them"] is True
    assert "may_never_have_reached_them" not in jobs[fine["id"]]


def test_one_the_employer_wrote_about_isnt_named(srv):
    """An email of the employer's is proof it went in."""
    job = _job(srv, status="applied")
    _pressed(job)
    srv.tracker().log_email(job["id"], "m-1", "confirmation", "We received your application", "2026-12-21")
    assert _named(srv) == []


@pytest.mark.parametrize("status", ["skipped", "rejected", "withdrawn", "interviewing", "offer", "saved"])
def test_one_that_is_over_or_further_along_isnt_named(srv, status):
    job = _job(srv, status=status)
    _pressed(job)
    assert _named(srv) == []


@pytest.mark.parametrize("lines, named", [
    ([("ready", 0, "")], True),
    ([("needs_you", 0, "your_submit")], True),
    ([("needs_you", 0, "bot_check"), ("ready", 0, "")], True),
    ([("ready", 3, "")], False),  # (it went through the application's steps)
    ([("ready", 2, ""), ("ready", 0, "")], False),  # (looked at again, at the end of them)
    ([("needs_you", 0, "bot_check")], False),  # (never called ready: sent by the person in their own browser)
    ([("ready", None, "")], False),  # (a line that doesn't count its steps says nothing)
    ([], False),
])
def test_one_the_person_marked_applied_is_named_where_the_desk_never_pressed_a_step(srv, lines, named):
    """Marked with "I submitted it myself" after the desk called the posting's page the review page: every pass it made
    there pressed nothing on the way (its history's `pages`), as a real application's never does."""
    job = _job(srv, status="applied", note="marked applied in the Job Desk")
    for outcome, pages, code in lines:
        _line(job, outcome, pages, code)
    _line(job, "marked_applied", None)
    assert _named(srv) == ([job["id"]] if named else [])


def test_one_marked_applied_elsewhere_isnt_named(srv):
    """The same history at an address that is no such posting, and at such a posting a job the tracker had as applied
    without the person's mark on the desk (found by an email, marked in the chat)."""
    other = _job(srv, "https://careers.example.com/jobs/9", "applied", "marked applied in the Job Desk")
    chat = _job(srv, note="told in the chat", status="applied")
    for job in (other, chat):
        _line(job, "ready")
    assert _named(srv) == []


def test_a_record_that_wont_read_names_nothing(srv):
    job = _job(srv)
    _pressed(job).write_text("[1", encoding="utf-8")
    assert _named(srv) == []
    _pressed(job).write_text('["x"]', encoding="utf-8")
    assert _named(srv) == []


def _desk(srv) -> Desk:
    desk = Desk(srv)
    desk.applier.start = lambda: None
    return desk


def _post(desk: Desk, *asks: tuple[str, dict]) -> list[tuple[int, dict]]:
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with _client(desk) as c:
                out = []
                for path, body in asks:
                    got = await c.post(path, json=body, headers={"x-desk-token": desk.token})
                    out.append((got.status_code, got.json()))
                return out
        finally:
            await desk.stop()
    return run(go())


def test_apply_again_puts_the_job_back_in_the_queue_for_the_persons_own_submit(srv):
    """Apply again: the job is no longer an application sent (no day it went in, so it counts in no day's total), the
    old press is set aside, not held against it, and it's filled afresh up to its review page: never sent by itself,
    whatever Submit for me says."""
    job = _job(srv, status="applied")
    record = _pressed(job)
    srv.tracker().update(job["id"], note="pressed Submit; no confirmation showed")
    desk = _desk(srv)
    desk.applier.auto_submit = True
    desk.applier.runs[job["id"]] = Run(job["id"], job["title"], job["company"], status="submitted", pressed_before=True,
                                       url=POSTING)
    assert [j["job_id"] for j in desk.state()["never_reached"]] == [job["id"]]
    (status, body), = _post(desk, (f"/api/job/{job['id']}/apply_again", {}))
    assert (status, body) == (200, {"ok": True})
    now = srv.tracker().get(job["id"])
    assert now["status"] == "saved" and not now["applied_at"]
    queued = desk.applier.runs[job["id"]]
    assert queued.status == "queued" and not queued.submit and not queued.pressed_before and not queued.url
    assert [j for kind, j in desk.applier.tasks if kind == "apply"] == [job["id"]]
    assert not record.exists() and list(record.parent.glob("submission-*.json")), "the old press is kept, set aside"
    assert not desk.applier._press_recorded(srv.tracker().get(job["id"]))
    assert desk.state()["never_reached"] == []
    assert any(e["note"] == never_reached.AGAIN for e in srv.tracker().events(job["id"]))


def test_a_press_after_apply_again_is_held_against_it_as_ever(srv):
    """Pressed again and not confirmed, the job may have gone in this time: never pressed again by itself."""
    job = _job(srv, status="applied")
    _pressed(job)
    desk = _desk(srv)
    _post(desk, (f"/api/job/{job['id']}/apply_again", {}))
    srv.tracker().update(job["id"], note="pressed Submit; no confirmation showed")
    assert desk.applier._press_recorded(srv.tracker().get(job["id"]))


def test_it_went_in_keeps_it_applied_and_never_names_it_again(srv):
    """It went in (the employer emailed the person, say): applied, and not named again, after a restart too."""
    waiting, marked = _job(srv), _job(srv, f"{SITE}/job/R2/Cashier", "applied", title="Cashier")
    _pressed(waiting)
    _pressed(marked, f"{SITE}/job/R2/Cashier")
    desk = _desk(srv)
    before = srv.tracker().get(marked["id"])["applied_at"]
    assert len(desk.state()["never_reached"]) == 2
    out = _post(desk, *((f"/api/job/{j['id']}/went_in", {}) for j in (waiting, marked)))
    assert [status for status, _ in out] == [200, 200]
    assert [srv.tracker().get(j["id"])["status"] for j in (waiting, marked)] == ["applied", "applied"]
    assert srv.tracker().get(marked["id"])["applied_at"] == before
    assert desk.state()["never_reached"] == [] and _desk(srv).state()["never_reached"] == []


@pytest.mark.parametrize("action", ["apply_again", "went_in"])
def test_no_other_job_is_put_back_or_marked_this_way(srv, action):
    """An application sent where applications are is never queued again, nor a job the page only thinks is named."""
    job = _job(srv, status="applied")
    _pressed(job, APPLY)
    desk = _desk(srv)
    (status, body), (gone, _) = _post(desk, (f"/api/job/{job['id']}/{action}", {}), (f"/api/job/999/{action}", {}))
    assert status == 400 and "isn't one" in body["error"] and gone == 400
    now = srv.tracker().get(job["id"])
    assert now["status"] == "applied" and now["applied_at"] == job["applied_at"]
    assert job["id"] not in desk.applier.runs and not desk.applier.tasks


def test_apply_again_waits_for_a_pass_under_way(srv):
    """A job being filled just now (its card's Carry on, say) isn't put back under its own pass."""
    job = _job(srv)
    _pressed(job)
    desk = _desk(srv)
    desk.applier.runs[job["id"]] = Run(job["id"], job["title"], job["company"], status="running")
    (status, body), = _post(desk, (f"/api/job/{job['id']}/apply_again", {}))
    assert status == 400 and "being filled" in body["error"]
    assert desk.applier.runs[job["id"]].status == "running"
    assert srv.tracker().get(job["id"])["status"] == "ready_to_submit"


def test_nothing_is_read_again_at_each_look_of_the_page(srv, monkeypatch):
    """The page asks for the desk's state every second or two: the records and the history are read once, and
    again only when something was noted, and only for a job at such a posting."""
    for i in range(3):
        _job(srv, f"https://boards.greenhouse.io/five/jobs/{i}", "applied")
    reads: list[int] = []
    real = history.read
    monkeypatch.setattr(history, "read", lambda: reads.append(1) or real())
    desk = _desk(srv)
    desk.state()
    assert reads == []
    job = _job(srv, status="applied", note="marked applied in the Job Desk")
    _line(job, "ready")
    desk = _desk(srv)
    for _ in range(4):
        assert [j["job_id"] for j in desk.state()["never_reached"]] == [job["id"]]
    assert len(reads) == 2  # (once for these, once for Home's minutes)
    srv.tracker().update(job["id"], note="something")  # (and once more when something was noted)
    for _ in range(4):
        desk.state()
    assert len(reads) == 3  # (these alone: the history itself hasn't changed)


def test_a_list_that_cant_be_read_leaves_the_page_working(srv, monkeypatch):
    def broken(_):
        raise OSError("disk")
    monkeypatch.setattr(never_reached, "found", broken)
    assert _desk(srv).state()["never_reached"] == []


@pytest.mark.skipif(not browser_available(), reason="needs a browser")
def test_home_names_them_with_apply_again_and_it_went_in(srv, monkeypatch):
    state = _desk_state(never_reached=[
        {"job_id": 41, "title": "Retail <b>Sales</b> Associate", "company": "Five Stores", "url": POSTING},
        {"job_id": 42, "title": "Cashier", "company": "Dollar Example", "url": f"{SITE}/job/R2"}])
    desk = _canned_desk(srv, monkeypatch, state)

    async def body(page):
        sent: list[str] = []

        async def took(route):
            sent.append(route.request.url.split("/api/")[1])
            await route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

        async def heard(dialog):
            asked.append(dialog.message)
            await (dialog.accept() if len(asked) > 1 else dialog.dismiss())

        page.on("dialog", heard)
        await page.route("**/api/job/**", took)
        box = page.locator("#notices .never-reached")
        await box.wait_for()
        said = " ".join((await box.inner_text()).split())
        await box.locator("li", has_text="Five Stores").get_by_role("button", name="Apply again").dblclick()
        await page.wait_for_function("document.getElementById('toast').textContent.startsWith('Back in the queue')")
        went_in = box.locator("li", has_text="Dollar Example").get_by_role("button", name="It went in")
        await went_in.click()  # (pressed by mistake: Cancel leaves it as it is)
        assert sent == ["job/41/apply_again"] and await went_in.is_enabled()
        await went_in.click()
        await page.wait_for_function("document.getElementById('toast').textContent === 'Kept as applied.'")
        await page.evaluate("location.hash = '#openings'")
        await page.wait_for_function("document.body.dataset.page === 'openings'")
        elsewhere = await page.locator("#notices .never-reached").count()
        return said, sent, elsewhere

    asked: list[str] = []
    said, sent, elsewhere = _on_canned_page(desk, "home", body)
    assert len(asked) == 2 and "Did the employer tell you" in asked[0]
    assert said.startswith("2 applications may never have reached the employer.")
    assert "Retail <b>Sales</b> Associate at Five Stores" in said and "Cashier at Dollar Example" in said
    assert "job alerts" in said
    assert sent == ["job/41/apply_again", "job/42/went_in"]
    assert elsewhere == 0


@pytest.mark.skipif(not browser_available(), reason="needs a browser")
def test_home_says_nothing_of_them_with_none(srv, monkeypatch):
    desk = _canned_desk(srv, monkeypatch, _desk_state(never_reached=[]))

    async def body(page):
        return await page.locator("#notices .never-reached").count()

    assert _on_canned_page(desk, "home", body) == 0


def test_the_words_the_tracker_keeps_are_never_taken_for_a_press():
    assert not never_reached.AGAIN.startswith("pressed Submit;") and not never_reached.WENT_IN.startswith("pressed")
    assert never_reached.AGAIN != never_reached.WENT_IN and pipeline.FINISHED >= {"applied"}


@pytest.mark.skipif(not browser_available(), reason="needs a browser")
def test_a_press_the_desk_turns_down_says_why_and_can_be_pressed_again(srv, monkeypatch):
    desk = _canned_desk(srv, monkeypatch, _desk_state(never_reached=[
        {"job_id": 41, "title": "Cashier", "company": "Five Stores", "url": POSTING}]))

    async def body(page):
        said: list[str] = []

        async def heard(dialog):
            said.append(dialog.message)
            await dialog.accept()

        page.on("dialog", heard)
        await page.route("**/api/job/**", lambda route: route.fulfill(
            status=400, content_type="application/json", body='{"error": "That job is being filled just now."}'))
        button = page.locator("#notices .never-reached").get_by_role("button", name="Apply again")
        await button.click()
        await page.wait_for_function("!document.querySelector('.never-reached button').disabled")
        return said, await button.is_enabled()

    said, enabled = _on_canned_page(desk, "home", body)
    assert enabled and any("being filled just now" in line for line in said), said

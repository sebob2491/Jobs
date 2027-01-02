"""How the desk tells the pages of an application apart, and what it reads of each, as it looks an application over
before it sends it by itself. On steps.html: every step drawn at one address."""

import asyncio
import functools
import json

import pytest

from job_apply import browser as browser_module
from job_apply import config, never_reached, pipeline
from job_apply.pipeline import Applier

from conftest import fixture_url, site_keeps, stored
from test_pipeline import listening, run, state, until

pytestmark = pytest.mark.usefixtures("quick")


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    monkeypatch.setattr(pipeline, "CORRECTIONS_WAIT", 20)  # (a busy test machine's reads)


async def answers(applier, r):
    """Each question on the card answered: a number for one that asks how many."""
    for q in r.questions:
        r.once[pipeline.question_key(q["label"])] = "3" if "years" in q["label"].lower() else "The north one"
    applier.resume(r.job_id)


def goes_through(srv, plan, then=(), description=""):
    """An application on steps.html (`plan`) with Submit for me on, and what the person does at each stop. The run, and
    what was sent (None: nothing)."""
    job = srv.add_job(url=fixture_url("site/steps.html") + f"?plan={plan}", title="Technician", company="Example Fab",
                      description=description)["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def stopped(r):
        await until(lambda: r.status not in ("queued", "running") and r.job_id not in applier._slots, about=state(r))

    async def go():
        tab = await srv.browser.page()
        await tab.goto(fixture_url("site/steps.html") + "?plan=words")
        await tab.evaluate("localStorage.clear()")
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await stopped(r)
            for act in then:
                assert r.status == "needs_you", (r.status, r.reason, r.look_at)
                await act(applier, r)
                await stopped(r)
            return r, json.loads((await stored(r)).get("sent") or "null")
        finally:
            await applier.stop()
    return run(go())


async def types(applier, r, **boxes):
    """The person's answers typed in the desk's browser by their boxes' ids, and Carry on pressed on the desk (`go`: the
    page's own button pressed there first)."""
    await listening(r)
    go = boxes.pop("go", False)
    for box, said in boxes.items():
        await r.page.click(f"#{box}")
        await r.page.keyboard.type(said)
    await r.page.keyboard.press("Tab")
    if go:
        await r.page.click("button[type=submit]")
        await asyncio.sleep(0.5)
    await applier.hear(r.job_id)
    await applier.corrections(r.job_id)
    applier.resume(r.job_id)


async def leaves_the_yes(applier, r):
    """The step waits for them: its list still shows what the desk chose for another question. Carry on."""
    assert (r.code, r.need) == ("box_not_filled", "stuck"), (r.reason, r.log)
    assert "asks another question now" in r.reason, r.reason
    applier.resume(r.job_id)


@pytest.mark.parametrize("plan, then, said", [
    ("jobs", [answers], "\u201c12\u201d"),
    ("between", [answers], "\u201c12\u201d"),  # (a page of words between two pages alike)
    # (their answer to one of two boxes of a name, on another page than the other)
    ("explains", [functools.partial(types, x2="Class on Tuesdays", locker="The north one")], "Taken off the line"),
    # (they went on themselves: the next step's box, drawn in the same element, holds the site's own)
    ("same", [functools.partial(types, one="The north one", go=True)], "\u201c12\u201d"),
    ("begun", [answers], "no page the desk went through asked for it"),
    ("letter", [], "\u201ctaylor-cover-letter.pdf\u201d"),
    ("words&over=number&grey", [], "a window with a Submit of its own is open"),
    ("folded", [answers], "\u201cI agree to receive text messages"),
    ("open", [answers], "\u201cI agree to receive text messages"),
    # (a Yes to another question, never gone on with till the person's Carry on)
    ("reused", [leaves_the_yes], "Do you agree to receive text messages about future openings"),
    ("arbitration", [], "you agree to binding arbitration"), ("shadow", [], "you agree to binding arbitration"),
    ("readonly", [], "you agree to binding arbitration"), ("jump", [], "went past steps 2 and 3"),
    ("signs", [], "there may be pages before it"), ("contact", [], "job alerts"),
    ("upload&lists=taylor-other-resume.pdf", [], "taylor-other-resume.pdf"),
    # (a resume the site kept from an earlier application, said by whose it is and not by its file's name)
    ("keeps", [], "it holds a resume from an earlier visit (\u201cSam Rivera\u2019s Resume (pdf)\u201d)"),
    ("nameless", [], "a question with choices was left empty, and the desk couldn't read what it asks"),
])
def test_whats_on_a_page_of_it_holds_it(srv, plan, then, said):
    r, sent = goes_through(srv, plan, then)
    assert r.status == "ready" and sent is None, (r.reason, r.log)
    assert said in " ".join(r.look_at), r.look_at


async def reopens(applier, r):
    """The tab lost at a stop, and the answer given on the card: the desk opens the application again."""
    await site_keeps(applier.srv, await stored(r))
    await r.page.close()
    await answers(applier, r)


async def deletes(applier, r):
    """The person deletes the file the site kept, at a stop."""
    await listening(r)
    await r.page.click("#del")
    await answers(applier, r)


async def picks_and_goes_on(applier, r):
    """The person picks an answer to a question the desk couldn't read, and presses the page's own way on."""
    await listening(r)
    await r.page.click("#q11")
    await applier.hear(r.job_id)  # (as the desk does by itself while it waits: before the page goes on)
    await types(applier, r, locker="The north one", go=True)


@pytest.mark.parametrize("plan, then", [("reopened", reopens), ("deleted", deletes), ("unread", picks_and_goes_on)])
def test_the_desks_own_resume_and_the_persons_own_pick_hold_nothing(srv, plan, then):
    """What the site says it holds is the desk's own file, put in before the application was opened again or since the
    old one was deleted; and a question read with no name was answered by the person."""
    r, sent = goes_through(srv, plan, [then])
    assert r.status == "submitted" and sent is not None, (r.reason, r.look_at, r.log)


def test_a_cover_letter_put_in_is_no_resume(srv, monkeypatch, tmp_path):
    """The old resume the site kept still goes, beside the desk's own cover letter under one heading for the two."""
    letter = tmp_path / "letter.pdf"
    letter.write_bytes(b"%PDF-1.4 a letter")
    load = config.Profile.load

    def with_letter(*a, **kw):
        prof = load(*a, **kw)
        prof.data["documents"]["cover_letter"] = str(letter)
        return prof
    monkeypatch.setattr(config.Profile, "load", staticmethod(with_letter))
    r, sent = goes_through(srv, "covers")
    assert [a["value"] for a in r.went_in.answers.values() if a["kind"] == "file"] == ["letter.pdf"], r.log
    assert r.status == "ready" and sent is None, r.look_at
    assert "it holds a resume from an earlier visit" in " ".join(r.look_at), r.look_at


def test_a_starred_question_beside_its_choices_is_asked_before_it_goes(srv):
    """SCREEN SPE USA's ten (ApplicantStack, live, Dec 24 2026), read with no name and not as required: the application
    was called ready with all ten empty, and nothing on it to look at."""
    r, sent = goes_through(srv, "cells")
    assert (r.status, sent) == ("needs_you", None), (r.reason, r.log)
    assert [q["label"] for q in r.questions] == ["* Are you able to climb a ladder?:"], r.questions


@pytest.mark.parametrize("over, sent", [("waiver", False), ("number", False), ("sure", True), ("waiver&aside", True)])
def test_the_persons_own_submit_never_presses_a_windows_that_agrees_to_more(srv, over, sent):
    """The site's window open over the review page as they press Submit on the card: its Submit isn't the application's
    where it waives a right or signs them up. One that only asks whether to send it is, as before;
    and the page's own is pressed where the window leaves it free."""
    out = {}

    async def go():
        r = await waits_for_theirs(srv, out, over)
        out.update(status=r.status, reason=r.reason)
    run(go())
    assert (out["sent"] is not None, out["agreed"]) == (sent, "sure" if over == "sure" else None), out
    assert sent or "Answer it in the desk's browser window" in out["reason"], out


def test_what_they_typed_before_the_desk_carried_on_by_itself_is_theirs(srv):
    """The step's button greyed till a box is filled: they fill it in the desk's browser and wait, as its card says."""
    async def waits(applier, r):
        assert r.code == "button_greyed" and r.watch_for, (r.code, r.reason)
        await listening(r)
        await r.page.click("#weld")
        await r.page.keyboard.type("3")
        await until(lambda: r.carried, about=state(r))
    r, sent = goes_through(srv, "greyed", [waits])
    assert r.status == "ready" and sent is None, (r.reason, r.log)  # (carried on by itself: its Submit is theirs)
    assert [value for value, _, _ in r.went_in.over.hand.values()] == ["3"] and r.look_at == [], r.look_at


def test_words_that_agree_to_more_since_the_last_look_stop_the_press():
    """Asked with the page as it's about to be pressed: what it says now, or nothing where that couldn't be read."""
    from job_apply.pipeline_sending import OwnPress

    page = {"fields": [], "actions": [{"id": "b1", "text": "Submit", "is_submit": True}]}
    for words, held in (("Review\nName Sam Rivera", ""), (None, "changed"),
                        ("By submitting, you agree to receive text messages about future openings.", "changed")):
        press = OwnPress(None, "", (), lambda: True, None)
        press.looked_over(None, page, "b1")
        assert bool(press.sure(page, words)) == bool(held) and press.held == held, words


async def waits_for_theirs(srv, out, over):
    """The review page of an application, Submit for me off, its Submit pressed on the card with `over` open there."""
    job = srv.add_job(url=fixture_url("site/steps.html") + f"?plan=words&over={over}", title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)
    tab = await srv.browser.page()
    await tab.goto(fixture_url("site/steps.html") + "?plan=words")
    await tab.evaluate("localStorage.clear()")
    applier.start()
    try:
        r = applier.enqueue(job["id"])
        for _ in range(2):
            await until(lambda: r.status not in ("queued", "running") and r.job_id not in applier._slots,
                        about=state(r))
            if out:
                break
            assert r.status == "ready" and "is open over the page" in " ".join(r.look_at), (r.reason, r.look_at)
            out["pressed"] = applier.submit_now(r.job_id)
        did = await stored(r)
        out.update(sent=did.get("sent"), agreed=did.get("agreed"))
        return r
    finally:
        await applier.stop()


def test_one_begun_before_the_desk_started_is_known_by_the_tracker(srv):
    """Skipped or failed since, with nothing found on it, its card is gone: what it was filled with is forgotten."""
    from job_apply.pipeline_sending import begun_before

    new, begun, again = (srv.add_job(url=f"https://jobs.example.com/{n}", title="Technician",
                                     company="Example Fab")["job"] for n in range(3))
    for job in (begun, again):
        srv.tracker().update(job["id"], status="in_progress", note="opened application")
    srv.tracker().update(begun["id"], status="skipped", note="skipped")
    srv.tracker().put_back(again["id"], never_reached.AGAIN)
    runs = [pipeline.Run(job["id"]) for job in (new, begun, again)]
    assert [begun_before(srv, r) for r in runs] == [False, True, False]
    srv.tracker().update(new["id"], status="in_progress", note="opened application")
    assert not begun_before(srv, runs[0])  # (its own pass began it)


def test_words_the_site_adds_as_its_about_to_be_pressed_hold_it(srv, monkeypatch):
    """Written by its script after the last look and before the press: read again right at the press, and held."""
    press = srv.browser.press_submit

    async def later(element_id, **kwargs):
        tab = await srv.browser.page()
        await tab.evaluate("saysMore()")
        return await press(element_id, **kwargs)

    monkeypatch.setattr(srv.browser, "press_submit", later)
    r, sent = goes_through(srv, "words")
    assert r.status == "ready" and sent is None, (r.reason, r.log)
    assert "agree to receive text messages" in " ".join(r.look_at), r.look_at


def test_an_application_the_site_goes_on_from_by_itself_may_have_pages_before_it(srv):
    """Signed in to an account of the person's from before, whose application opens at a page that asks for no name:
    begun earlier, it may hold pages the desk never saw. An account made just now has none, nor has the page a form
    asks for a resume on first."""
    asks = {"headings": ["Questions"], "fields": [{"id": "a1", "kind": "text", "label": "Years of welding"}]}
    upload = {"headings": ["Your resume"], "fields": [{"id": "a1", "kind": "file", "label": "Resume"}]}
    said = []
    out = {**asks, "actions": [{"id": "b1", "text": "Sign Out"}]}
    for data, page, run_kw in ((asks, "account", {}), (out, "posting", {}), (asks, "posting", {}),
                               (asks, "account", {"account_in": True}), (upload, "account", {})):
        r = pipeline.Run(1, "Technician", "Example Fab", **run_kw)
        r.went_in.over.step(f"{page} 0", frozenset({"0"}), data)
        r.went_in.over.step("application 1", frozenset({"1"}), data)
        Applier(srv)._first_page(r, data, pipeline.config.Profile.load(), False, "Questions")
        said.append(r.went_in.over.opened_at)
    assert said == ["Questions", "Questions", "", "", ""]


def test_a_step_seen_before_its_boxes_were_drawn_wasnt_looked_at(srv):
    """Its progress bar names the step already: it counts as seen once the desk goes on from it, or sees its boxes."""
    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/steps.html") + "?plan=counted")
        applier, r = Applier(srv), pipeline.Run(1)
        data = await srv.browser.read_again()
        await applier._look_over(r, data, "words")
        before = set(r.went_in.over.numbers)
        r.went_in.over.going_on(data)
        return before, r.went_in.over.numbers
    assert run(go()) == (set(), {1})


@pytest.mark.parametrize("plan", ["words", "counted", "upload", "upload&lists=resume.pdf",
                                  "upload&lists=resume (1).pdf"])
def test_nothing_on_any_page_of_it_and_it_goes(srv, plan):
    r, sent = goes_through(srv, plan)
    assert r.status == "submitted" and sent["ln"] == "Rivera", (r.reason, r.look_at, r.log)


def test_a_page_a_dialog_stopped_the_desk_on_was_looked_over(srv):
    """The site's invitation comes up as the page is filled: the person says no, and goes on from it themselves."""
    async def says_no(applier, r):
        await r.page.click("#no")
        await r.page.click("button:has-text('Save and Continue')")
        await asyncio.sleep(0.3)
        applier.resume(r.job_id)
    r, sent = goes_through(srv, "invites", [says_no])
    assert r.status == "ready" and sent is None and "\u201c12\u201d" in " ".join(r.look_at), (r.reason, r.look_at)


def test_what_the_posting_says_of_applying_is_read_as_the_search_kept_it(srv):
    said = "By applying to this job, you are agreeing to receive text messages about this and other jobs here."
    r, sent = goes_through(srv, "words", description=f"Keep the line running.\n{said}")
    assert r.status == "ready" and sent is None and "agreeing to receive text messages" in r.look_at[0], r.look_at


def test_an_identity_number_known_by_its_boxs_own_name_is_never_shown(srv):
    r, sent = goes_through(srv, "ssn")
    assert r.status == "ready" and sent is None and "12345" not in " ".join(r.look_at), r.look_at
    assert "shows an answer" in " ".join(r.look_at) or "showed an answer" in " ".join(r.look_at), r.look_at


def test_what_the_site_ticks_on_an_accounts_page_as_its_filled_is_looked_at(srv):
    """The desk's own tick there (its terms) goes by the account's rules."""
    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/steps.html") + "?plan=words")
        await page.evaluate("""() => { document.title = 'Register'; document.getElementById('app').innerHTML =
          '<h2>Register</h2><form><label for=u>Email</label><input id=u><label for=p>Password</label>'
          + '<input id=p type=password><input type=checkbox id=t><label for=t>I agree to the Terms of Use</label>'
          + '<input type=checkbox id=s><label for=s>I agree to receive text messages about future openings</label>'
          + '<button>Create Account</button></form>'; }""")
        applier, r = Applier(srv), pipeline.Run(1)
        data = await srv.browser.read_again()
        await applier._look_over(r, data, "account")
        assert not r.went_in.over.looks
        await page.evaluate("document.getElementById('t').checked = document.getElementById('s').checked = true")
        await applier._account_left(r, [f["id"] for f in data["fields"] if "Terms" in f["label"]])
        return [look.label for look in r.went_in.over.looks.values()]
    [label] = run(go())
    assert "text messages" in label


def test_a_frame_that_never_answers_doesnt_hold_the_page(srv, monkeypatch):
    """A chat's frame on the page whose server is down; one with boxes of the form in it is never left out."""
    monkeypatch.setattr(browser_module, "READ_TIMEOUT", 1)

    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/steps.html") + "?plan=words")
        await page.evaluate("""() => { const f = document.createElement('iframe'); f.srcdoc = '<p>Chat</p>';
          document.body.append(f); }""")
        await asyncio.sleep(0.3)
        frame = page.frames[-1]

        async def never(*_args):
            await asyncio.sleep(30)
        monkeypatch.setattr(frame, "evaluate", never)
        said = await srv.browser.all_words(10_000)
        await srv.browser.read_again()
        srv.browser._fields[f"{srv.browser._frame_prefix(frame, page)}h1"] = {}
        with pytest.raises(browser_module._Hung):
            await srv.browser.all_words(10_000)
        return said
    assert "Your details" in run(go())


def test_the_resume_a_page_says_it_kept():
    from job_apply.review_check import kept_resume

    assert kept_resume("My Documents\nSam Rivera\u2019s Resume (pdf)\nLast Updated: 10/12/2026") \
        == "Sam Rivera\u2019s Resume (pdf)"
    assert kept_resume("Sam Rivera's R\u00e9sum\u00e9 (docx) View Resume")
    for line in ("Upload your resume (pdf)", "Resume (pdf, docx)", "Sam Rivera's Cover Letter (pdf)", "", None):
        assert kept_resume(line) == "", line


def test_the_files_a_page_lists():
    from job_apply.review_check import other_files

    ours = {"sam_rivera_resume.pdf", "cover letter.docx"}
    assert other_files("Resume: taylor-other.pdf\nRemove", ours) == ["taylor-other.pdf"]
    assert other_files("Sam Rivera Resume.pdf\nDelete\nCover_Letter (2).docx Remove", ours) == []
    assert other_files("taylor-resume.pdf\nRemove", {"resume.pdf"}) == ["taylor-resume.pdf"]
    assert other_files("Rivera_resume_20261224.pdf\nRemove", {"resume.pdf"}, ["Sam", "Rivera"]) == []
    # (as Workday, SuccessFactors, Phenom and Oracle write them)
    for line in ("{}: Successfully Uploaded!", "{}\n1.36 KB", "{}(12/23/2026)", "Résumé\n{}", "Resume/CV: {} Download",
                 "Delete document {} Opens a dialog", "Download document {}. Last Modified: 12/23/2026 Required"):
        assert other_files(line.format("sam_rivera_resume.pdf"), ours) == [], line
        assert other_files(line.format("taylor-other.pdf"), ours) == ["taylor-other.pdf"], line
    assert other_files("Delete document Taylor Resume.pdf", {"resume.pdf"}) == ["Taylor Resume.pdf"]
    assert other_files("sam_rive\u2026.pdf\nsam_ri...me.pdf", ours) == []
    assert other_files("taylor\u2026.pdf", ours) == ["taylor\u2026.pdf"]
    for line in ("Accepted: .pdf, .docx\nRemove", "Accepted file format: .rtf, .txt, .doc, .docx or .pdf",
                 ".doc, .docx, .pdf",
                 "Upload your résuméPDF or Word (.docx), up to 10 MB", "Download our benefits-guide.pdf\nNext",
                 "Read more in benefits-guide.pdf before you apply"):
        assert other_files(line, ours) == [], line


# ------------------------------------------------------- a box under words the desk never agrees to (accept_notices)
_CALLS = ("I hereby consent to receive prerecorded or autodialed telephone calls or text messages from or on behalf "
          "of Example Health via an automated system about work-related subjects.")
_RELEASE = ("I release from all liability Example Fab, its agents, and all persons and organizations that give it "
            "information about me.")
_PRIVACY = ("Example Fab collects your personal information to consider your application. We may share it with our "
            "affiliates. See our terms of use. I certify that my answers are true and complete. I authorize Example "
            "Fab to conduct a background check.")


def attests(srv, words, label, extra=""):
    """A page of an application with `words` over one required box (`label`), and what the desk does with it under
    settings.accept_notices: the run, the questions left and whether the box is ticked."""
    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/steps.html") + "?plan=words")
        await page.evaluate("""([words, label, extra]) => { document.getElementById('app').innerHTML =
          '<h2>Voluntary Disclosures</h2><h3>Terms and Conditions</h3><p></p>' + extra
          + '<input type=checkbox id=t required><label for=t></label><button>Submit</button>';
          document.querySelector('#app p').textContent = words;
          document.querySelector('#app label').textContent = label; }""", [words, label, extra])
        applier, r = Applier(srv), pipeline.Run(1)
        data = await srv.browser.inspect(include_dropdown_options=False)
        pending = [f for f in data["fields"] if f.get("required")]
        left = await applier._attest(r, pending)
        left = await applier._said_above(left)
        return r, left, await page.evaluate("document.getElementById('t').checked")
    return run(go())


@pytest.mark.parametrize("words, label, sentence", [
    (_CALLS, "I consent to the above terms and conditions.", "autodialed"),
    (_RELEASE, "I agree to the Terms and Conditions", "release from all liability"),
    (_RELEASE, "Yes, I have read and consent to the terms and conditions", "release from all liability"),
    ("I hereby release employers and schools from all liability in responding to inquiries. " + "Our history. " * 90,
     "I have read and agree to the terms and conditions", "release employers and schools"),
    # (its list of who is released set apart by semicolons, which 0.4.85 held)
    ("I hereby release Example Fab; its officers, directors and employees; and every person or company that gives "
     "information about me from all liability for doing so.", "I agree to the Terms and Conditions",
     "its officers, directors"),
    ("I authorize Example Fab to verify my statements, and I release: (a) Example Fab and its agents; (b) my past "
     "employers, schools and references; and (c) any other person who gives information, from any and all liability.",
     "I certify that the above information is true and complete", "from any and all liability"),
    # (who is released listed at length, before the liability)
    ("I release Example Fab, its agents, and all persons and organizations that give it information about me from all "
     "liability.", "I agree to the Terms and Conditions", "from all liability"),
    ("I hereby release Example Fab, its officers, employees, agents, and all persons, schools, companies and "
     "organizations supplying such information from any and all liability.", "I agree to the Terms and Conditions",
     "from any and all liability"),
    ("By checking the box below, you consent to receive automated calls and texts from Example Fab.",
     "I certify my answers are true", "automated calls"),
])
def test_a_box_under_words_the_desk_never_agrees_to_is_the_persons(srv, words, label, sentence):
    """HonorHealth's, Microchip's and Panera's "I agree" boxes (the full runs of 0.4.82 and 0.4.84), ticked for the
    person under autodialed calls and releases from liability."""
    r, left, ticked = attests(srv, words, label)
    assert not ticked and r.agreed == [], r.log
    [q] = left
    assert sentence in q["about"], q


def test_a_box_under_a_privacy_notice_and_the_truth_of_the_answers_is_still_ticked(srv):
    r, left, ticked = attests(srv, _PRIVACY, "I have read and agree to the Privacy notice and Terms of use.")
    assert ticked and left == [], (r.log, left)
    [agreed] = r.agreed
    assert "Example Fab collects your personal information" in agreed["words"] \
        and agreed["heading"].startswith("I have read"), agreed


def test_a_box_on_a_page_the_desk_cant_read_is_the_persons(srv, monkeypatch):
    async def unread(most):
        raise TimeoutError("the frame never answered")
    monkeypatch.setattr(srv.browser, "all_words", unread)
    r, left, ticked = attests(srv, _PRIVACY, "I agree to the Terms of Use")
    assert not ticked and len(left) == 1 and r.agreed == [], r.log


def test_the_card_of_a_bare_i_agree_says_the_release_above_it_not_only_the_end_of_the_words(srv):
    """Matheson's "I agree*": the end of the words above it cut off the release from liability in them."""
    words = ("I hereby release the Company and its representatives from liability to me in performing the "
             "investigation. " + "AT-WILL: your employment may end at any time. " * 20
             + "I AGREE TO ALL OF THE FOREGOING.")
    r, left, ticked = attests(srv, words, "I agree*")
    [q] = left
    assert not ticked and "release the Company and its representatives from liability" in q["about"], q


_ARBITRATION = ("Any claim arising out of your application or employment is subject to binding arbitration, and not "
                "to a trial by jury.")
_AUTODIAL = "You will receive autodialed calls and pre-recorded messages from Example Fab at this number."
_AT_WILL = "Employment with Example Fab is at will and may be terminated at any time, with or without cause."
# (beside an at-will line, which alone is taken: test_at_will)
_PAY_CUT = "Example Fab may reduce your wages at any time."
_TALENT = "You will be added to our Talent Community and will receive job alerts and marketing emails."
_TERMS = "I agree to the Terms and Conditions"
_TICK = '<input type=checkbox id=t required><label for=t>{}</label>'

_WINDOW = f'<div role=dialog aria-label="Terms and Conditions" style="display:none"><p>{_RELEASE}</p></div>'
_LINKED = '<label><input type=checkbox id=t required> I agree to the <a href="{}">terms and conditions</a></label>'


def box_page(srv, html, plain=_RELEASE):
    """A page of an application (`html`) and what the desk does with its required boxes under
    settings.accept_notices: the run, the questions left and whether the box `t` is ticked. `plain`: the words of a
    web component, for a div `sh`."""
    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/steps.html") + "?plan=words")
        await page.evaluate("""([html, plain]) => { document.getElementById('app').innerHTML =
          '<h2>Voluntary Disclosures</h2><h3>Terms and Conditions</h3>' + html + '<button>Submit</button>';
          const s = document.getElementById('sh');
          if (s) s.attachShadow({mode: 'open'}).innerHTML = s.className === 'folded'
            ? '<details><summary>Read the terms</summary><p>' + plain + '</p></details>' : '<p>' + plain + '</p>'; }""",
                            [html, plain])
        await page.wait_for_timeout(200)
        applier, r = Applier(srv), pipeline.Run(1)
        data = await srv.browser.inspect(include_dropdown_options=True)
        left = await applier._attest(r, [f for f in data["fields"] if f.get("required")])
        left = await applier._said_above(left)
        return r, left, await page.evaluate("(document.getElementById('t') || {}).checked === true")
    return run(go())


@pytest.mark.parametrize("html", [
    f"<p>{_ARBITRATION}</p>" + _TICK.format(_TERMS),
    f"<p>{_AUTODIAL}</p>" + _TICK.format("I consent to the above terms and conditions."),
    f"<p>{_TALENT}</p>" + _TICK.format(_TERMS),
    f"<iframe srcdoc='<p>{_RELEASE}</p>'></iframe><br>" + _TICK.format(_TERMS),
    f"<textarea readonly rows=3 cols=40>{_RELEASE}</textarea><br>" + _TICK.format(_TERMS),
    "<div id=sh></div>" + _TICK.format(_TERMS),
    f"<details><summary>Read the terms</summary><div><p>{_RELEASE}</p></div></details>" + _TICK.format(_TERMS),
    _TICK.format("I agree to the Terms and Conditions below") + f"<p>{_RELEASE}</p>",
    _TICK.format(_TERMS) + f"<div style='height:80px;overflow:auto'><p>{_RELEASE}</p></div>",
    f"<fieldset><legend>I have read and agree to the terms and conditions</legend><p>{_RELEASE}</p>"
    + _TICK.format("I agree") + "</fieldset>",
    f"<p>{_ARBITRATION}</p><label for=n>Full name</label><input id=n><br>" + _TICK.format(_TERMS),
    f"<p>{_ARBITRATION}</p><input type=checkbox id=o><label for=o>Email me about this application</label><br>"
    + _TICK.format(_TERMS),
    f"<ul><li>{_ARBITRATION[:-1]}</li></ul><label for=n>Full name</label><input id=n><br>" + _TICK.format(_TERMS),
    '<label><input type=checkbox id=t required><span><span><x-i18n><span>I agree with the <span><a href="#">terms and '
    'conditions</a></span></span></x-i18n></span></span></label>'
    f'<div role=dialog aria-label="Terms and Conditions" style="display:none"><h1>Terms and Conditions</h1><p>Please '
    f'read this statement.</p><p>{_RELEASE}</p><button>Close</button></div>',
    f'{_LINKED.format("#legal")}<div class=modal id=legal style="display:none"><p>{_RELEASE}</p></div>',
    f'{_LINKED.format("/apply.html#legal")}<div id=legal style="display:none"><p>{_RELEASE}</p></div>',
    f'<div role=dialog aria-label="Apply">{_LINKED.format("#")}<div role=dialog aria-label="Terms &amp; Conditions" '
    f'style="display:none"><p>{_RELEASE}</p></div></div>',
    f'{_LINKED.format("#")}<div class=modal style="display:none"><div role=dialog aria-label="Terms and Conditions">'
    f'<p>{_RELEASE}</p></div></div>',
    f'<div>{_TICK.format("I agree to the terms and conditions")} <a href="#">Terms and Conditions</a>'
    f'<div role=dialog aria-label="Terms and Conditions" style="display:none"><p>{_RELEASE}</p>'
    f'<p>{"More words of them. " * 90}</p></div></div>',
    f'{_LINKED.format("#legal")}<div class=modal id=legal style="display:none"><p>{_AT_WILL} {_PAY_CUT}</p></div>',
    f'<p>Please read our <a href="#">Terms and Conditions</a>.</p><div>{_TICK.format(_TERMS)} <a href="#p">Privacy</a>'
    f"</div>{_WINDOW}",
    f'<div><div><div><div><div><button>?</button>{_TICK.format(_TERMS)}</div></div></div></div><a href="#">Terms and '
    f"Conditions</a></div>{_WINDOW}",
    "<div id=sh class=folded></div>" + _TICK.format(_TERMS),
    f"{_TICK.format(_TERMS)}<br><button>Submit</button><p>{_ARBITRATION}</p>",
    "<fieldset><legend>I certify that the information below is true and I agree to the terms</legend>"
    f"<p>{_RELEASE}</p>" + _TICK.format("Yes") + "</fieldset>",
], ids=["arbitration", "autodial", "talent", "frame", "textarea", "shadow", "folded", "below-said", "below",
        "legend", "past-a-name", "past-a-tick", "list", "window", "window-by-id", "by-address",
        "window-in-window", "window-around", "link-beside", "window-pay-cut", "another-link-nearer", "a-help-button",
        "folded-in-a-component", "under-the-button", "legend-yes"])
def test_terms_wherever_they_stand_leave_the_box_to_the_person(srv, html):
    r, left, ticked = box_page(srv, html)
    assert not ticked and r.agreed == [] and len(left) == 1, r.log


def test_a_privacy_box_under_another_boxes_own_words_is_still_ticked(srv):
    """The optional text message box's sentence and a release answered No by its own question belong to those."""
    for above in ('<p>By checking this box, you agree to receive text messages from Example Fab.</p>'
                  '<input type=checkbox id=s><label for=s>SMS consent (optional)</label>',
                  '<p>I release Example Fab from any and all liability.</p><label for=q>Do you agree to this release?'
                  '</label><select id=q><option value="">Select</option><option selected>No</option>'
                  '<option>Yes</option></select>'):
        r, left, ticked = box_page(srv, above + f"<h4>Privacy</h4><p>{_PRIVACY}</p>"
                                   + _TICK.format("I have read and accept the Privacy Notice"))
        assert ticked and left == [], (above, left)


def test_what_a_terms_box_doesnt_answer_to_leaves_it_ticked(srv):
    """A footer past the page's button, a window no link beside the box opens, and the privacy statement in one that a
    link does, which speaks of what it isn't (American Express', BDO's and onsemi's saved pages)."""
    policy = ("This statement describes our processing, or when you join a Talent Community. Example Fab does not "
              "interview by text messages. Accepting these conditions does not represent an offer of employment.")
    terms = f"<p>{_PRIVACY}</p>" + _TICK.format("I accept the Terms of Use")
    for after in ("<br><button>Submit</button><footer>Join our Talent Community to receive job alerts.</footer>",
                  f'<div role=dialog aria-label="Leave this page?" style="display:none"><p>{_RELEASE}</p></div>',
                  f'<label><input type=checkbox id=z checked> <a href="#">Terms of Use</a></label><div role=dialog '
                  f'aria-label="Terms of Use" style="display:none"><p>{policy}</p></div>'):
        r, left, ticked = box_page(srv, terms + after)
        assert ticked and left == [], (after, left)


@pytest.mark.parametrize("line", [
    "Physicians on a J-1 visa waiver are welcome to apply for this job.",
    "You will represent the company in arbitration and mediation of labor matters",
    "Medical plan with a tuition waiver for employees and their dependents", "This position is at-will."])
def test_a_postings_words_above_the_form_leave_the_terms_box_ticked(srv, line):
    page = f"<p>{line}</p><label for=n>Full name</label><input id=n><br>" + _TICK.format(_TERMS)
    r, left, ticked = box_page(srv, page)
    assert ticked and left == [], left


def test_terms_folded_shut_in_the_forms_own_frame_leave_the_box_to_the_person(srv):
    inner = (f"<details><summary>Read the terms</summary><p>{_RELEASE}</p></details>" + _TICK.format(_TERMS)
             ).replace("'", "&#39;")
    r, left, ticked = box_page(srv, f"<iframe width=600 height=300 srcdoc='{inner}'></iframe>")
    assert r.agreed == [] and len(left) == 1, r.log


def test_a_bare_i_agree_keeps_the_words_above_it_on_its_card(srv):
    """Under an arbitration part with its own box, the card of the certification's "I agree" quoted the arbitration
    alone."""
    r, left, ticked = box_page(
        srv, "<h4>Arbitration</h4><p>I waive my right to a jury trial and agree to binding arbitration.</p>"
        '<input type=checkbox id=a checked><label for=a>I have read the Arbitration Agreement</label>'
        "<h4>Certification</h4><p>I certify that the information in this application is true and complete.</p>"
        + _TICK.format("I agree"))
    [q] = left
    assert "information in this application is true" in q["about"] and "jury" not in q["about"], q["about"]

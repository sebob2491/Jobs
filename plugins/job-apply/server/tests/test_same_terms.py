""""Agree to these same terms next time" (the owner's call, Jan 1 2027): the person reads a terms box once on the card,
and the desk ticks it again only where every word of its terms is the same, at the same employer's site. Arbitration,
waivers, releases, pay cuts, sign-ups and a name that signs stay the person's every time."""

import json
import urllib.parse

import pytest

from job_apply import agreements, config
from job_apply.desk import Desk

from conftest import fixture_url, person_browser, site_keeps
from test_pages_looked_over import quick, state, stored, until  # noqa: F401 (quick: a fixture)
from test_pipeline import notice_settings, run as run_loop

pytestmark = pytest.mark.usefixtures("quick")

TERMS = "I agree with the Terms and Conditions and Applicant Privacy Notice"
# A line the desk's own reading leaves to the person, and that is none of what the choice is never offered for
LINE = "The Company may change its hiring practices and policies at any time, with or without notice."
NEVER = {
    "arbitration": "Any dispute is decided by binding arbitration.",
    "jury": "I waive my right to a jury trial.",
    "release": "I release the Company from all liability for giving this information.",
    "non-compete": "I agree not to compete with the Company for one year after I leave.",
    "typed name": "Type your full name below to sign.",
    "pay cut": "The Company may reduce my wages at any time.",
    "texts": "You agree to receive text messages from the Company.",
    "marketing": "You agree to receive marketing from the Company.",
}


def drive(srv, company="Example Fab", page="site/oracle-terms-box.html", agree=False, **query):
    """A job driven to its stop; with `agree`, then the person's Yes on its card with the choice ticked, and on."""
    url = fixture_url(page) + ("?" + urllib.parse.urlencode(query) if query else "")
    job = srv.add_job(url=url, title="Technician", company=company)["job"]
    desk = Desk(srv)
    applier = desk.applier
    applier.auto_submit = True

    async def go():
        await srv.browser.page()
        # (the site starts each load with nothing sent: a file: page may never see another tab's clearing of it)
        await site_keeps(srv, {"sent": "null"})
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            done = lambda: r.status not in ("queued", "running") and r.job_id not in applier._slots  # noqa: E731
            await until(done, about=state(r))
            asked = [dict(q) for q in r.questions]
            read = {k: dict(v) for k, v in getattr(r, "terms", {}).items()}
            if agree:
                label = asked[0]["label"]
                desk.answer(job["id"], [{"label": label, "value": "Yes", "remember": False, "agree_next": True,
                                         "terms_id": asked[0]["id"],
                                         "terms_sha": read.get(asked[0]["id"], {}).get("sha", "")}])
                await until(lambda: r.status == "submitted" and done(), about=state(r))
            return r, json.loads((await stored(r)).get("sent") or "null"), asked, read
        finally:
            await applier.stop()
    return run_loop(go())


def kept():
    path = config.home() / agreements.FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


@pytest.mark.parametrize("page", ["site/oracle-terms-box.html", "site/plain-terms-box.html"])
def test_terms_agreed_to_once_are_ticked_again(srv, page):
    extra = {"extra": LINE} if "oracle" in page else {}
    r, sent, asked, read = drive(srv, page=page, agree=True, **extra)
    (q,), (terms,) = asked, read.values()
    assert q["next_time"] == "Example Fab" and "hiring practices" in terms["text"] and "changed" not in q, q
    (entry,) = kept()
    assert entry["employer"] == "Example Fab" and set(entry) == {"place", "sha", "employer", "on", "about"}, entry
    assert "hiring" not in json.dumps(entry)  # (never the terms' words)
    # (a new desk, as after a restart, and another job at the same employer)
    r, sent, asked, _ = drive(srv, page=page, **extra, n="2")
    assert r.status == "submitted" and sent["agreed"] is True and not r.look_at, (r.status, r.reason, r.look_at, r.log)
    (line,) = r.public()["went_in"]["agreed"]
    assert "you agreed to these same terms on" in line and not asked, line
    assert not any("hiring practices" in x for x in r.log), r.log


def test_one_word_changed_is_the_persons_again(srv):
    drive(srv, agree=True, extra=LINE)
    r, sent, asked, _ = drive(srv, extra=LINE.replace("practices", "procedures"), n="2")
    (q,) = asked
    assert sent is None and r.status == "needs_you" and q["changed"] == kept()[0]["on"], (r.status, q)


def test_the_same_words_at_another_employer_are_the_persons(srv):
    drive(srv, agree=True, extra=LINE)
    r, sent, asked, _ = drive(srv, company="Other Fab", extra=LINE, n="2")
    (q,) = asked
    assert sent is None and q["next_time"] == "Other Fab" and "changed" not in q, (r.status, q)


@pytest.mark.parametrize("kind", sorted(NEVER))
def test_what_is_never_agreed_ahead_is_neither_offered_nor_taken_from_what_was_kept(srv, kind):
    extra = f"{LINE} {NEVER[kind]}"
    r, sent, asked, read = drive(srv, extra=extra)
    (q,), (terms,) = asked, read.values()
    assert sent is None and "next_time" not in q and NEVER[kind].rstrip(".") in q["held_line"], q
    agreements.add(terms["place"], "Example Fab", terms["label"], terms["sha"])  # (as if one had been kept)
    r, sent, asked, _ = drive(srv, extra=extra, n="2")
    assert sent is None and r.status == "needs_you" and "held_line" in asked[0], (r.status, r.log)


def test_with_the_setting_off_nothing_kept_is_ticked(srv, job_apply_home):
    drive(srv, agree=True, extra=LINE)
    assert len(kept()) == 1
    notice_settings(job_apply_home, accept_notices=False)
    r, sent, asked, read = drive(srv, extra=LINE, n="2")
    assert sent is None and r.status == "needs_you" and not read and "next_time" not in asked[0], (r.status, asked)


@pytest.mark.parametrize("how", ["framed", "second"])
def test_terms_that_cannot_be_read_whole_are_the_persons(srv, how):
    drive(srv, agree=True, extra=LINE)
    r, sent, asked, read = drive(srv, extra=LINE, **{how: "1"})
    (q,) = asked
    assert sent is None and not read and "next_time" not in q and q["changed"], (r.status, q)


def test_forgotten_is_the_persons_again(srv):
    drive(srv, agree=True, extra=LINE)
    assert agreements.forget(agreements.listed()[0]["id"]) and not kept()
    r, sent, asked, _ = drive(srv, extra=LINE, n="2")
    assert sent is None and asked[0]["next_time"] == "Example Fab", (r.status, asked)


def test_a_release_of_information_is_offered_and_a_page_line_for_texts_is_another_boxs():
    release = "I authorize the release of information about me by my former employers and references."
    assert agreements.held_by("I agree to the terms", release) == ""
    words = ("Mobile Phone\nGive your mobile number to receive text messages about jobs.\n" + LINE
             + "\nI agree with the Terms *\nNEXT")
    phone = {"id": "p", "kind": "text", "label": "Mobile Phone"}
    box = {"id": "b", "kind": "checkbox", "label": "I agree with the Terms"}
    terms = agreements.terms_of(words, box, [phone, box], [], [])
    assert "text messages" not in terms and "hiring practices" in terms, terms
    taken_in = {**box, "label": "I agree to the above"}
    terms = agreements.terms_of(words.replace("I agree with the Terms", "I agree to the above"), taken_in,
                                [phone, taken_in], [], [])
    assert "text messages" in agreements.held_by(taken_in["label"], terms), terms


def test_the_card_shows_the_terms_and_your_answers_forgets_them(srv, job_apply_home):
    desk = Desk(srv)
    desk.search.update(status="done", at=10**10)
    job = srv.add_job(url=fixture_url("site/oracle-terms-box.html") + "?" + urllib.parse.urlencode({"extra": LINE}),
                      title="Technician", company="Example Fab")["job"]

    async def go():
        await desk.start(port=0, open_browser=False)
        desk.applier.start()
        try:
            r = desk.applier.enqueue(job["id"], submit=False)
            await until(lambda: r.status == "needs_you", about=state(r))
            async with person_browser() as browser:
                page = await browser.new_page()
                page.on("dialog", lambda d: d.accept())
                await page.goto(desk.url)
                choice = page.locator("[data-agree-next]")
                await choice.wait_for(state="visible")
                text = await page.inner_text(".termstext")
                assert "hiring practices" in text and "Contact" in text and not await choice.is_checked()
                sent = await page.evaluate("async () => (await (await fetch('/api/state', {headers: "
                                           "{'X-Desk-Token': token}})).text())") if await page.evaluate(
                    "typeof token !== 'undefined'") else json.dumps([x.public() for x in desk.applier.runs.values()])
                assert "Privacy team" not in sent and "privacy team" not in sent
                await page.select_option("form[data-answer] select[data-q]", "Yes")
                await choice.check()
                await page.click(f"[data-job-act='save'][data-job='{job['id']}']")
                await until(lambda: kept(), about=state(r))
                await page.goto(desk.url + "#answers")
                await page.wait_for_selector("[data-agreement-forget]")
                words = await page.inner_text("#agreements-card")
                assert "Example Fab" in words and kept()[0]["on"] in words, words
                await page.click("[data-agreement-forget]")
                await page.wait_for_selector("#agreements-card", state="hidden")
                assert kept() == []
        finally:
            await desk.applier.stop()
            await desk.stop()

    run_loop(go())

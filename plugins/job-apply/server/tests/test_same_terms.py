""""Agree to these same terms next time" (the owner's call, Jan 1 2027): the person reads a terms box once on the card,
and the desk ticks it again only where every word of its terms is the same, at the same employer's site. Arbitration,
waivers, releases, pay cuts, sign-ups and a name that signs stay the person's every time."""

import asyncio
import json
import urllib.parse

import pytest
import yaml

from job_apply import agreements, config
from job_apply.desk import Desk
from job_apply.formjs import BOX_TERMS_JS

from conftest import fixture_url, person_browser, site_keeps
from test_pages_looked_over import quick, state, stored, until  # noqa: F401 (quick: a fixture)
from test_pipeline import notice_settings, run as run_loop

pytestmark = pytest.mark.usefixtures("quick")


LINE = "The Company may change its hiring practices and policies at any time, with or without notice."
COVERS = ["past employers and references can give information about you",
          "an offer depends on a drug screen and a background check"]
FIXTURE = "site/oracle-terms-box.html"


def address(page=FIXTURE, **query):
    return fixture_url(page) + ("?" + urllib.parse.urlencode(query) if query else "")


def read_box(srv, url, box="#legal-disclaimer-checkbox", html=None):
    """The desk's own reading of a page's box (formjs.BOX_TERMS_JS)."""
    async def go():
        tab = await srv.browser.page()
        await tab.goto(url)
        if html is not None:
            await tab.set_content(html)
        return await tab.locator(box).evaluate(BOX_TERMS_JS)
    return run_loop(go())


@pytest.fixture
def listed(srv, tmp_path, monkeypatch):
    """Puts the terms of a page (its query as given) on a list of the test's own, as a person who read them would."""
    path, entries = tmp_path / "known_terms.yaml", []
    monkeypatch.setattr(agreements, "KNOWN", path)

    def add(page=FIXTURE, **query):
        got = read_box(srv, address(page, **query))
        assert not got["missing"], got
        entries.append({**agreements.digests(got["label"], got["html"], got["links"]), "covers": COVERS,
                        "read": "2027-01-02"})
        path.write_text(yaml.safe_dump(entries), encoding="utf-8")
    return add


def drive(srv, company="Example Market", page=FIXTURE, agree=False, submit=True, **query):
    """A job driven to its stop; with `agree`, then the person's Yes on its card with the choice ticked, and on."""
    url = address(page, **query)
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
            r = applier.enqueue(job["id"], submit=submit)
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


BIG = {"busy": "1", "long": "1", "extra": LINE}


def test_listed_terms_agreed_to_once_are_ticked_again(srv, listed):
    listed(**BIG)
    r, sent, asked, read = drive(srv, agree=True, **BIG)
    (q,), (terms,) = asked, read.values()
    assert q["covers"] == COVERS and q["linked"] and q["next_time"] == "Example Market" and "changed" not in q, q
    assert len(terms["text"]) > 14000 and "hiring practices" in terms["text"], len(terms["text"])
    assert "pages the desk didn't read: https://example.com/; " in terms["text"], terms["text"][-400:]
    (entry,) = kept()
    assert entry["employer"] == "Example Market" and set(entry) == {"place", "sha", "employer", "on", "about"}, entry
    assert "application lapses" not in json.dumps(entry)  # (never the window's words)
    # (a new desk, as after a restart, and another job at the same employer)
    r, sent, asked, _ = drive(srv, n="2", **BIG)
    assert r.status == "submitted" and sent["agreed"] is True and not r.look_at, (r.status, r.reason, r.look_at, r.log)
    (line,) = r.public()["went_in"]["agreed"]
    assert "you agreed to these same terms on" in line and not asked, line
    assert not any("not on the read list" in x for x in r.log), r.log


CHANGED = {
    "one word": {"extra": LINE.replace("practices", "procedures")},
    "one link": {"extra": LINE, "html": "<a href='https://example.com/v2'></a>"},
    "a hidden character": {"extra": LINE.replace("practices", "prac\u200btices")},
    "a byte order mark": {"extra": LINE.replace("practices", "prac\ufefftices")},
    "words css hides": {"extra": LINE, "html": "<p style='display:none'>Any dispute goes to arbitration.</p>"},
}


@pytest.mark.parametrize("what", sorted(CHANGED))
def test_any_difference_is_the_persons_again(srv, listed, what):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)
    r, sent, asked, _ = drive(srv, n="2", **CHANGED[what])
    (q,) = asked
    assert sent is None and r.status == "needs_you" and q["changed"] == kept()[0]["on"], (r.status, q)
    assert "next_time" not in q, q


# The reviewer's texts: none is on a list, whatever words they use (br, a hidden hyphen, a document by another name)
BAD = {
    "a waiver over two lines": "<div>For any claim I waive any<br>jury<br>trial.</div>",
    "a soft hyphen": "<p>Disputes go to binding arbi\u00adtration.</p>",
    "a linked program": "<p>I agree to be bound by the <a href='https://x.example/1.pdf'>Solutions Program</a>.</p>",
    "a picture": "<img src='t.png' alt='Page 2' width=700 height=900>",
    "a group lawsuit": "<p>Any dispute is settled by an umpire, and I will not bring a group lawsuit.</p>",
    "a time limit": "<p>I agree to shorten the time limit for filing a lawsuit to six months.</p>",
    "a non-compete": "<p>I will not work for another grocery store for one year after leaving.</p>",
    "inventions": "<p>Anything I create while employed belongs to the Company.</p>",
}


@pytest.mark.parametrize("what", sorted(BAD))
def test_terms_not_on_the_list_are_never_offered_or_ticked(srv, listed, what):
    listed(extra=LINE)
    bad = {"extra": LINE, "html": BAD[what]}
    r, sent, asked, read = drive(srv, **bad)
    (q,) = asked
    assert sent is None and "next_time" not in q, q
    for terms in read.values():  # (as if one had been kept)
        agreements.add(terms["place"], "Example Market", terms["label"], terms["sha"])
    r, sent, asked, _ = drive(srv, n="2", **bad)
    assert sent is None and r.status == "needs_you" and "next_time" not in asked[0], (r.status, r.log)


def test_agreeing_to_terms_not_listed_keeps_nothing_and_says_so_in_the_log(srv, listed):
    r, sent, asked, read = drive(srv, agree=True, extra=LINE)
    assert "next_time" not in asked[0] and r.status == "submitted" and not kept(), (r.status, asked)
    (line,) = [x for x in r.log if "not on the read list" in x]
    got = read_box(srv, address(extra=LINE))
    sha = agreements.digests(got["label"], got["html"], got["links"])["text"]
    assert line.startswith(f"terms not on the read list: {sha[:12]}, ") and line.endswith(" characters"), line


def test_the_same_words_at_another_employer_are_the_persons(srv, listed):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)
    r, sent, asked, _ = drive(srv, company="Other Market", extra=LINE, n="2")
    (q,) = asked
    assert sent is None and q["next_time"] == "Other Market" and "changed" not in q, (r.status, q)


@pytest.mark.parametrize("pages", [1, 2])
def test_forgotten_before_the_send_stops_it(srv, listed, pages):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)
    url = address(extra=LINE, n="2", **({"one": "1"} if pages == 1 else {}))
    job = srv.add_job(url=url, title="Technician", company="Example Market")["job"]
    desk = Desk(srv)

    async def go():
        await srv.browser.page()
        await site_keeps(srv, {"sent": "null"})
        desk.applier.start()
        try:
            r = desk.applier.enqueue(job["id"], submit=False)
            done = lambda: r.status not in ("queued", "running") and r.job_id not in desk.applier._slots  # noqa: E731
            await until(done, about=state(r))
            assert r.status == "ready" and any("same terms" in x for x in r.log), (r.status, r.log)
            assert agreements.forget(agreements.listed()[0]["id"])
            desk.applier.submit_now(job["id"])
            await until(lambda: any("forget" in x for x in r.log) and done(), about=state(r))
            assert json.loads((await stored(r)).get("sent") or "null") is None, r.log
            if pages == 1:  # (the box still there: unticked, and asked about again)
                desk.applier.resume(job["id"])
                await until(lambda: r.questions and done(), about=state(r))
                assert r.questions[0]["next_time"] == "Example Market", r.questions
        finally:
            await desk.applier.stop()
    run_loop(go())


def test_with_the_setting_off_nothing_kept_is_ticked(srv, job_apply_home, listed):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)
    assert len(kept()) == 1
    notice_settings(job_apply_home, accept_notices=False)
    r, sent, asked, read = drive(srv, extra=LINE, n="2")
    assert sent is None and r.status == "needs_you" and not read and "next_time" not in asked[0], (r.status, asked)


@pytest.mark.parametrize("how", ["framed"])
def test_terms_that_cannot_be_read_whole_are_the_persons(srv, listed, how):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)
    r, sent, asked, read = drive(srv, extra=LINE, **{how: "1"})
    (q,) = asked
    assert sent is None and not read and "next_time" not in q and q["changed"], (r.status, q)


def test_forgotten_is_the_persons_again(srv, listed):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)
    assert agreements.forget(agreements.listed()[0]["id"]) and not kept()
    r, sent, asked, _ = drive(srv, extra=LINE, n="2")
    assert sent is None and asked[0]["next_time"] == "Example Market", (r.status, asked)


def test_the_card_shows_the_terms_and_your_answers_forgets_them(srv, job_apply_home, listed):
    listed(extra=LINE)
    desk = Desk(srv)
    desk.search.update(status="done", at=10**10)
    job = srv.add_job(url=fixture_url("site/oracle-terms-box.html") + "?" + urllib.parse.urlencode({"extra": LINE}),
                      title="Technician", company="Example Market")["job"]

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
                card = await page.inner_text("form[data-answer]")
                assert COVERS[1] in card and "they can change" in card, card
                assert "It links to pages the desk didn't read: https://example.com/; " in text, text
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
                assert "Example Market" in words and kept()[0]["on"] in words, words
                await page.click("[data-agreement-forget]")
                await page.wait_for_selector("#agreements-card", state="hidden")
                assert kept() == []
        finally:
            await desk.applier.stop()
            await desk.stop()

    run_loop(go())


def test_carry_on_those_too_resumes_the_others_stopped_on_the_same_box(srv, job_apply_home, listed):
    listed(extra=LINE)
    url = fixture_url("site/oracle-terms-box.html") + "?" + urllib.parse.urlencode({"extra": LINE})
    ids = [srv.add_job(url=f"{url}&n={n}", title=f"Technician {n}", company="Example Market")["job"]["id"]
           for n in (1, 2, 3)]
    desk = Desk(srv)
    desk.search.update(status="done", at=10**10)

    async def go():
        await desk.start(port=0, open_browser=False)
        desk.applier.start()
        try:
            runs = [desk.applier.enqueue(i, submit=False) for i in ids]
            await until(lambda: all(r.status == "needs_you" for r in runs), about=state(runs[2]))
            async with person_browser() as browser:
                tab = await browser.new_page()
                await tab.goto(desk.url)
                card = tab.locator(f"form[data-answer='{ids[0]}']")
                await card.locator("[data-agree-next]").wait_for(state="visible", timeout=30000)
                await card.locator("select[data-q]").select_option("Yes")
                await card.locator("[data-agree-next]").check()
                await tab.click(f"[data-job-act='save'][data-job='{ids[0]}']")
                more = tab.locator("[data-act='carry-same']").first
                await more.wait_for(state="attached", timeout=30000)
                await asyncio.sleep(1)
                assert [r.status for r in runs[1:]] == ["needs_you"] * 2  # (nothing until the press)
                await more.evaluate("b => b.click()")
                await until(lambda: all(r.status == "ready" for r in runs), about=state(runs[2]))
                assert all(any("same terms" in x for x in r.log) for r in runs[1:])
        finally:
            await desk.applier.stop()
            await desk.stop()

    run_loop(go())

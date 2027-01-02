"""The choice to agree to the same terms next time fails closed (the review of Jan 2 2027): it's offered only where
every word that could be agreed to was read. Made-up pages: each has one thing the desk can't read, or words it once
left out."""

import json
import types

import pytest

from job_apply import agreements, config
from job_apply.desk import Desk
from job_apply.formjs import BOX_TERMS_JS

from conftest import fixture_url, person_browser
from test_pages_looked_over import quick, state, until  # noqa: F401 (quick: a fixture)
from test_pipeline import run as run_loop

TERMS = ("<p>I authorize my past employers and the references I name to give the Company information about me.</p>"
         "<p>I understand that employment depends on my passing a background check after an offer is made.</p>"
         "<p>The Company may change its hiring practices and policies at any time, with or without notice.</p>")
ABOVE = "I agree to the terms above"
LINK = "I agree with the <a href='{}'>Terms and Conditions</a>"


def window(body=TERMS, title="Terms and Conditions"):
    return f"<div role=dialog style='display:none'><h2>{title}</h2>{body}</div>"


def page(mid=TERMS, label=ABOVE, tail="", top="", after=""):
    return (f"{top}<h1>Apply</h1><form><label for=em>Email Address *</label> <input id=em required>{mid}"
            f"<label><input type=checkbox id=agree required> {label} *</label>{tail}"
            f"<button type=button id=send>Submit</button></form>{after}")


def read(srv, html):
    async def go():
        tab = await srv.browser.page()
        await tab.goto(fixture_url("site/steps.html") + "?plan=words")
        await tab.set_content(html)
        return await tab.locator("#agree").evaluate(BOX_TERMS_JS)
    return run_loop(go())


SHADOW = ("<x-t></x-t><script>document.querySelector('x-t').attachShadow({mode: 'open'}).innerHTML = "
          "'<p>See the <a href=v1.pdf>Conditions</a></p>'</script>")
UNREAD = {
    "embed": page(TERMS + "<embed src='t.pdf' type='application/pdf'>"),
    "frame": page(TERMS + "<iframe srcdoc='<p>Words.</p>'></iframe>"),
    "picture": page(TERMS + "<img src=t.png alt='' width=300 height=200>"),
    "picture in a window": page("", LINK.format("#"), window(TERMS + "<img src=t.png alt=''>")),
    "shadow root": page(TERMS + SHADOW),
    "words drawn by css": ("<style>.x::after{content:'you give up every claim'}</style>"
                           + page(TERMS + "<p class=x></p>")),
    "href beside a window of that title": page("", LINK.format("full.pdf"), window()),
    "a link in the window": page("", LINK.format("#"), window(TERMS + "<p>The rest is <a href='r.pdf'>here</a>.</p>")),
    "a link elsewhere": page(TERMS, "I agree to the Terms and Conditions",
                             top="<p>Read our <a href='tc.html'>Terms and Conditions</a>.</p>"),
    "a span that opens": page(TERMS, "I agree to the <span onclick=\"window.open('t.html')\">Terms</span>"),
    "a clickable by the box": page(TERMS + "<div onclick='more()'>Applicant Privacy Policy</div>"),
    "a second document unlinked": page("", LINK.format("#") + " and the Privacy Policy", window()),
    "filled when opened": page("", LINK.format("#w1"), window(TERMS + "<div id=w1></div>")),
    "in a window of its own": "<div role=dialog aria-modal=true>" + page(TERMS, LINK.format("full.pdf")) + "</div>",
}


@pytest.mark.parametrize("what", sorted(UNREAD))
def test_what_cannot_be_read_leaves_the_box_to_the_person(srv, what):
    assert read(srv, UNREAD[what])["missing"], what


JURY = "I waive my right to a jury trial."
OTHER = "<label><input type=checkbox id=adult> I am at least 18 years old</label>"
PHONE_LESS = "The Company may text my mobile phone with job offers."
READ = {
    "above another box": (page(f"<p>{JURY}</p>{OTHER}{TERMS}", "I agree to all of the terms above"), JURY),
    "folded away": (page(TERMS + f"<div style='display:none'><p>{JURY}</p></div><button type=button>More</button>"),
                    JURY),
    "below the buttons": (page(TERMS, "I agree to the terms below", after=f"<p>{JURY}</p>"), JURY),
    "a text line by no phone box": (page(TERMS + f"<p>{PHONE_LESS}</p>"), PHONE_LESS),
}


@pytest.mark.parametrize("what", sorted(READ))
def test_every_word_of_the_form_is_among_the_terms(srv, what):
    html, line = READ[what]
    got = read(srv, html)
    assert line in got["form"], got


def test_a_plain_form_and_a_plain_window_are_read_whole(srv):
    for html in (page(), page("", LINK.format("#"), window()), page(TERMS + OTHER)):
        got = read(srv, html)
        assert not got["missing"] and "I am at least 18" not in got["form"], got


def test_a_texts_line_goes_to_a_phone_box_only_where_it_stands_beside_one():
    box = {"id": "b", "kind": "checkbox", "label": "I agree with the Terms"}
    phone = {"id": "p", "kind": "text", "label": "Mobile Phone"}
    form = f"Mobile Phone\nEmail\nOne.\nTwo.\n{PHONE_LESS}"
    assert PHONE_LESS in agreements.terms_of("", box, [phone, box], [], [], form)


HELD = [
    "Any dispute is resolved only by a neutral arbitrator.",
    "Every claim goes to a neutral decision maker whose ruling is final and binding.",
    "Disputes are settled by a private judge and not in a court.",
    "I will hold the Company and its agents harmless.",
    "I discharge all former employers from any liability.",
    "I give up all claims against the Company.",
    "I covenant not to sue the Company.",
    "My typed name is my signature.",
    "The cost of uniforms will be taken out of my paycheck.",
    "The Company may text my mobile phone with job offers.",
    "Message and data rates may apply.",
    "We may use your information for marketing purposes.",
    "You will hear of offers from our partners.",
    "We may sell your personal information to third parties.",
    "We share applicant details with our affiliates.",
    "Any invention I make belongs to the Company.",
    "May we send you text messages?",
    "Will you waive your right to a jury trial?",
]


@pytest.mark.parametrize("line", HELD)
def test_these_are_never_agreed_to_ahead(line):
    assert agreements.held_by("I agree to the terms above", line)


def test_a_day_that_is_no_day_is_not_kept(job_apply_home):
    agreements.add("p|c", "C", "L", "s")
    path = config.home() / agreements.FILE
    entry = json.loads(path.read_text(encoding="utf-8"))[0]
    path.write_text(json.dumps([{**entry, "on": "soon"}]), encoding="utf-8")
    assert agreements.listed() == [] and agreements.find("p|c", "s") is None


def card_and_press(sha="shown"):
    run = types.SimpleNamespace(
        questions=[{"id": "b", "label": "I agree *", "next_time": "C"}],
        terms={"b": {"place": "p|c", "employer": "C", "label": "I agree", "text": "T", "sha": "shown"}})
    return run, [{"label": "I agree *", "value": "Yes", "agree_next": True, "terms_id": "b", "terms_sha": sha}]


def test_a_press_for_other_terms_than_the_card_showed_keeps_nothing(job_apply_home):
    assert Desk._agree_next_time(*card_and_press("older")) and agreements.listed() == []
    assert Desk._agree_next_time(*card_and_press()) is None and len(agreements.listed()) == 1


def test_a_file_that_cannot_be_written_is_said_not_raised(job_apply_home, monkeypatch):
    def no(*_):
        raise PermissionError("denied")
    monkeypatch.setattr(agreements, "_write", no)
    assert "ask you again" in Desk._agree_next_time(*card_and_press())


@pytest.mark.usefixtures("quick")
def test_a_label_with_a_star_gets_its_terms_and_a_stale_card_keeps_nothing(srv, job_apply_home):
    desk = Desk(srv)
    desk.search.update(status="done", at=10**10)
    job = srv.add_job(url=fixture_url("site/plain-terms-box.html"), title="Technician", company="Example Fab")["job"]

    async def go():
        await desk.start(port=0, open_browser=False)
        desk.applier.start()
        try:
            r = desk.applier.enqueue(job["id"], submit=False)
            await until(lambda: r.status == "needs_you", about=state(r))
            async with person_browser() as browser:
                tab = await browser.new_page()
                await tab.goto(desk.url)
                choice = tab.locator("[data-agree-next]")
                await choice.wait_for(state="visible", timeout=20000)
                for t in r.terms.values():  # (the job's box has other words now than the card shows)
                    t.update(text="Words nobody was shown", sha="other")
                await tab.select_option("form[data-answer] select[data-q]", "Yes")
                await choice.check()
                async with tab.expect_response(lambda x: "/api/jobs/" in x.url or "answer" in x.url):
                    await tab.click(f"[data-job-act='save'][data-job='{job['id']}']")
                assert agreements.listed() == []
        finally:
            await desk.applier.stop()
            await desk.stop()

    run_loop(go())

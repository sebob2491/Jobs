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
WHOLE = "I understand that the Company may change how it hires people"


def window(body=TERMS, title="Terms and Conditions"):
    return f"<div role=dialog style='display:none'><h2>{title}</h2>{body}</div>"


def page(mid="", label=WHOLE, tail="", top="", after=""):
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
    "embed": page("<embed src='t.pdf' type='application/pdf'>"),
    "frame": page("<iframe srcdoc='<p>Words.</p>'></iframe>"),
    "picture": page("<img src=t.png width=300 height=200>"),
    "picture in a window": page("", LINK.format("#"), window(TERMS + "<img src=t.png alt=''>")),
    "shadow root": page(SHADOW),
    "words drawn by css": "<style>.x::after{content:'you give up every claim'}</style>" + page("<p class=x></p>"),
    "words css takes from an attribute": ("<style>.x::after{content:attr(data-w)}</style>"
                                          + page("<p class=x data-w='You give up every claim'></p>")),
    "words in a tooltip": page("", WHOLE + " <span title='The rest is that you give up every claim'>(i)</span>"),
    "href beside a window of that title": page("", LINK.format("full.pdf"), window()),
    "a span that opens": page("", "I agree to the <span onclick=\"window.open('t.html')\">Terms</span>"),
    "a second document unlinked": page("", LINK.format("#") + " and the Privacy Policy", window()),
    "filled when opened": page("", LINK.format("#w1"), window(TERMS + "<div id=w1></div>")),
    "in a window of its own": "<div role=dialog aria-modal=true>" + page("", LINK.format("full.pdf")) + "</div>",
    "a document named and not opened": page(TERMS, "I agree to the Terms and Conditions"),
    "words above": page(TERMS, ABOVE),
    "words elsewhere on this page": page(TERMS, "I agree to everything on this page"),
    "two links in the label": page("", LINK.format("#") + " and <a href=#>more</a>", window()),
    "a link elsewhere in the form": page("<p>The <a href='program.pdf'>Solutions Program</a>.</p>"),
    "a named page linked in the window": page("", LINK.format("#"), window(
        TERMS + "<a href='https://x.example/d'>Dispute Agreement</a>")),
    "a named address linked in the window": page("", LINK.format("#"), window(
        TERMS + "<a href='https://x.example/arbitration.pdf'>here</a>")),
}


@pytest.mark.parametrize("what", sorted(UNREAD))
def test_what_cannot_be_read_leaves_the_box_to_the_person(srv, what):
    assert read(srv, UNREAD[what])["missing"], what


def offered(got):
    return not got["missing"] and not agreements.speaks(got["rest"])


JURY = "I waive my right to a jury trial."
OTHER = "<label><input type=checkbox id=adult> I am at least 18 years old</label>"
PHONE_LESS = "The Company may text my mobile phone with job offers."
NOT_OFFERED = {
    "a waiver elsewhere": page(f"<p>{JURY}</p>{OTHER}"),
    "folded away": page(f"<div style='display:none'><p>{JURY}</p></div><button type=button>More</button>"),
    "below the buttons": page(after=f"<p>{JURY}</p>"),
    "in a button": page("<h3><button type=button>By agreeing I give up my right to a jury trial</button></h3>"),
    "in a read-only box": page("<textarea readonly>Any dispute is decided by binding arbitration.</textarea>"),
    "in a filled box": page("<input readonly value='I give up every claim against the Company.'>"),
    "a document clickable": page("<div onclick='more()'>Applicant Privacy Policy</div>"),
    "a text line by no phone box": page(f"<p>{PHONE_LESS}</p><p>One.</p><p>Two.</p>", top="<p>Three.</p>"),
    "a question about texts": page("<fieldset><legend>May we text you about jobs?</legend></fieldset>"),
    "a footer that says what applying agrees to": page(after="<footer>By applying you agree to our rules.</footer>"),
}


@pytest.mark.parametrize("what", sorted(NOT_OFFERED))
def test_words_elsewhere_that_speak_of_agreeing_leave_it_to_the_person(srv, what):
    assert not offered(read(srv, NOT_OFFERED[what])), what


def win(body=TERMS):
    return page("", LINK.format("#"), window(body))


OFFERED = {
    "the label is the whole of it": page(),
    "a window": win(),
    "a logo that says what it is": win("<img src=l.png alt='Example Fab' width=80 height=40>" + TERMS),
    "a small drawing": win("<svg width=16 height=16><path d='M0 0'/></svg>" + TERMS),
    "an anchor and a mail address": win(TERMS + "<a href='#s2'>Section 2</a> <a href='mailto:p@example.com'>write</a>"),
    "another box and a counter": page(OTHER + "<span>3 of 40 characters</span><p>Night Clerk, Store 12</p>"),
    "a footer": page(after="<footer><a href='/privacy'>Privacy Policy</a> <a href='https://x.example/'>Home</a></footer>"),
    "a line about texts beside a phone box": page(
        f"<label for=ph>Mobile Phone</label><input id=ph><p>{PHONE_LESS}</p>"),
}


@pytest.mark.parametrize("what", sorted(OFFERED))
def test_the_two_shapes_are_offered(srv, what):
    got = read(srv, OFFERED[what])
    assert offered(got), got


def test_a_title_or_a_counter_does_not_change_what_is_agreed_to(srv):
    one, two = (read(srv, page(f"<p>{x}</p>", LINK.format("#"), window())) for x in ("Night Clerk", "Day Baker"))
    assert (one["windows"], one["links"]) == (two["windows"], two["links"])


def test_the_pages_a_window_links_to_are_listed(srv):
    got = read(srv, win(TERMS + "<a href='https://x.example/privacy'>our privacy page</a>"))
    assert offered(got) and got["links"] == ["our privacy page (https://x.example/privacy)"], got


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
    "I agree to have any dispute decided by an impartial third party rather than in a courtroom.",
    "I agree to settle any dispute by alternative dispute resolution.",
    "All employment claims must be submitted to JAMS for a decision both sides must accept.",
    "The rules of the AAA apply.",
    "Disputes are resolved through the Dispute Resolution Program.",
    "I will bring claims only in my individual capacity.",
    "Claims may not be joined or combined with those of other applicants.",
    "I release any person or organization from any and all liability.",
    "I absolve the Company of all responsibility.",
    "I hereby release and forever discharge the Company.",
    "I hereby hold the Company free from any liability.",
    "No person giving information shall have any liability to me.",
    "I agree that no former employer shall be liable for anything it says about me.",
    "By entering my name I am signing this agreement.",
    "Sign and date this form.",
    "Applicant Signature",
    "I authorize the Company to share my application with other employers.",
    "Your details may be passed to other companies that are hiring.",
    "I agree that the Company may contact me about future openings.",
    "I agree to be called about other jobs.",
]


@pytest.mark.parametrize("line", HELD)
def test_these_are_never_agreed_to_ahead(line):
    assert agreements.held_by("I agree to the terms above", line)


LET_THROUGH = [
    "My electronic signature will have the same authority and legal effect as my original signature.",
    "Employment depends on my passing a drug screen and a background check after an offer is made.",
    "Some positions need a medical examination, and I must show documents that prove my identity.",
    "I authorize my past employers and the references I name to give the Company information about me.",
]
STILL_THEIRS = [
    "I authorize my references to give information and I release them from any liability.",
    "Type your full name below as your electronic signature.",
    "Any dispute is decided by binding arbitration.",
    "I waive my right to a jury trial.",
    "I authorize the Company to conduct a background check on me.",
    "I have read the Background Check Disclosure under the Fair Credit Reporting Act.",
    "I consent to the Company obtaining a consumer report about me.",
    "You agree to receive text messages from the Company.",
    "We may share your application with other employers.",
]


@pytest.mark.parametrize("line", LET_THROUGH)
def test_what_the_owner_let_through_is_offered(line):
    assert agreements.held_by("I agree to the terms", line) == ""


@pytest.mark.parametrize("line", STILL_THEIRS)
def test_what_stays_the_persons(line):
    assert agreements.held_by("I agree to the terms", line)


def test_a_box_to_type_in_inside_the_window_keeps_it_theirs(srv):
    assert read(srv, win(TERMS + "<label>Full name <input></label>"))["missing"]


DENIALS = ["We do not sell your personal information.",
           "We do not sell your personal data, and we do not share it for marketing.",
           "We will never use your information for marketing purposes."]


@pytest.mark.parametrize("line", DENIALS)
def test_a_sentence_that_only_denies_is_passed_over(line):
    assert agreements.held_by("I agree", line) == ""


@pytest.mark.parametrize("line", [
    "We do not sell your personal information except to our partners.",
    "We do not sell your information, but we may share it with advertisers for marketing.",
    "We never sell your data without telling you, and you agree to receive marketing emails.",
    "We will not sell your data and will send you promotional messages."])
def test_a_denial_with_more_to_it_is_not(line):
    assert agreements.held_by("I agree", line)


def test_a_bare_name_and_date_after_the_box_sign_it():
    box = {"id": "b", "kind": "checkbox", "label": "I agree"}
    name, date = ({"id": i, "kind": "text", "label": x} for i, x in (("n", "Full name"), ("d", "Date")))
    assert agreements.held_by("I agree", "", [box, name, date], "b") == "Full name"
    assert agreements.held_by("I agree", "", [box, date], "b") == "Date"
    assert agreements.held_by("I agree", "", [name, box], "b") == ""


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
def test_a_press_on_a_stale_card_keeps_nothing(srv, job_apply_home):
    desk = Desk(srv)
    desk.search.update(status="done", at=10**10)
    job = srv.add_job(url=fixture_url("site/oracle-terms-box.html"), title="Technician", company="Example Fab")["job"]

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


def test_the_sentence_by_the_phone_option_is_that_options():
    said = "By giving a mobile number you agree to get updates about your application by SMS."
    assert not agreements.speaks(f"Communicate by phone instead\n{said}\nNEXT")
    assert agreements.speaks(f"Email Address\n{said}\nNEXT")

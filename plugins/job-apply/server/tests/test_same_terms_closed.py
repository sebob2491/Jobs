"""The choice to agree to the same terms next time fails closed (the review of Jan 2 2027): it's offered only where
the terms are on the shipped list of texts that were read, by the sums of their label, words and links, and every part
of them was read. Made-up pages."""

import hashlib
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from job_apply import agreements, config
from job_apply.desk import Desk

from conftest import fixture_url, person_browser
from test_same_terms import COVERS, LINE, address, drive, kept, listed, read_box  # noqa: F401 (listed: a fixture)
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
    return read_box(srv, fixture_url("site/steps.html") + "?plan=words", "#agree", html)


def sums(got):
    return agreements.digests(got["label"], got["html"], got["links"])


def win(body=TERMS):
    return page("", LINK.format("#"), window(body))


SHADOW = ("<x-t></x-t><script>document.querySelector('x-t').attachShadow({mode: 'open'}).innerHTML = "
          "'<p>See the <a href=v1.pdf>Conditions</a></p>'</script>")
CLOSED = ("<x-c></x-c><script>customElements.define('x-c', class extends HTMLElement { constructor() { super(); "
          "this.attachShadow({mode: 'closed'}).innerHTML = '<p>You give up every claim</p>'; } })</script>")
CSS = "<style>.x::after{content:'you give up every claim'}</style><p class=x></p>"
UNREAD = {
    "embed": win(TERMS + "<embed src='t.pdf' type='application/pdf'>"),
    "frame": win(TERMS + "<iframe srcdoc='<p>Words.</p>'></iframe>"),
    "picture": win(TERMS + "<img src=t.png width=300 height=200>"),
    "a logo that says what it is": win("<img src=l.png alt='Example Market' width=80 height=40>" + TERMS),
    "a small drawing": win("<svg width=16 height=16><path d='M0 0'/></svg>" + TERMS),
    "a picture with words for it, larger than a logo": win(TERMS + "<img src=t.png alt='Page 2' width=700 height=900>"),
    "a picture of no known size": win(TERMS + "<img src=t.png alt=''>"),
    "a background picture": win(TERMS + "<div style='background-image:url(t.png);height:90px'></div>"),
    "a canvas": win(TERMS + "<canvas></canvas>"),
    "a video": win(TERMS + "<video></video>"),
    "shadow root": win(TERMS + SHADOW),
    "a closed shadow root": win(TERMS + CLOSED),
    "words drawn by css": win(TERMS + CSS),
    "words css takes from an attribute": win(TERMS + "<style>.y::after{content:attr(data-w)}</style>"
                                             "<p class=y data-w='You give up every claim'></p>"),
    "a comment among the terms": win(TERMS + "<!-- more -->"),
    "a script among the terms": win(TERMS + "<script>1</script>"),
    "a style among the terms": win(TERMS + "<style>p{display:none}</style>"),
    "a picture in the label": page("", WHOLE + " <img src=t.png width=300 height=200>"),
    "words in a tooltip": page("", WHOLE + " <span title='The rest is that you give up every claim you "
                               "have now or may ever have'>(i)</span>"),
    "href beside a window of that title": page("", LINK.format("full.pdf"), window()),
    "a title that only holds the link's words": page(
        "", "I agree with the <a href='#'>Terms</a>", window(title="Terms of the Program")),
    "a span that opens": page("", "I agree to the <span onclick=\"window.open('t.html')\">Terms</span>"),
    "a second document unlinked": page("", LINK.format("#") + " and the Privacy Policy", window()),
    "filled when opened": page("", LINK.format("#w1"), window(TERMS + "<div id=w1></div>")),
    "in a window of its own": "<div role=dialog aria-modal=true>" + page("", LINK.format("full.pdf")) + "</div>",
    "a document named and not opened": page(TERMS, "I agree to the Terms and Conditions"),
    "words above": page(TERMS, ABOVE),
    "words elsewhere on this page": page(TERMS, "I agree to everything on this page"),
    "two links in the label": page("", LINK.format("#") + " and <a href=#>more</a>", window()),
    "a link that runs a script": win(TERMS + "<a href='javascript:more()'>more</a>"),
    "a box to type in": win(TERMS + "<label>Full name <input></label>"),
}


@pytest.mark.parametrize("what", sorted(UNREAD))
def test_what_cannot_be_read_leaves_the_box_to_the_person(srv, what):
    got = read(srv, UNREAD[what])
    assert got["missing"] or got["part"], what  # (part: offered only where those very words are on the read list)


READ = {
    "the label is the whole of it": page(),
    "a window": win(),
    "an anchor and a mail address": win(TERMS + "<a href='#s2'>Section 2</a> <a href='mailto:p@example.com'>write</a>"),
    "frames, pictures and links outside it": page(
        "<iframe srcdoc='<p>w</p>'></iframe><img src=t.png width=300 height=200>"
        "<a href='d.pdf'>Supporting Documents</a>",
        LINK.format("#"), window()),
    "a window linking an agreement by name": win(TERMS + "<a href='https://x.example/arbitration.pdf'>here</a>"),
}


@pytest.mark.parametrize("what", sorted(READ))
def test_what_can_be_read_whole(srv, what):
    assert not read(srv, READ[what])["missing"], what


def oracle(outside="", inside="", title="Terms and Conditions", buttons="<button>Agree</button> <button>×</button>"):
    return page("", LINK.format("#"), (
        f"<div role=dialog style='display:none'><h2>{title}</h2>{outside}"
        f"<div class='app-dialog__content basic-formatter'>{TERMS}{inside}</div>{buttons}</div>"))


def test_oracles_content_element_is_the_text_and_only_its_title_and_buttons_stand_outside(srv):
    got = read(srv, oracle())
    assert not got["missing"] and got["html"].startswith('<div class="app-dialog__content'), got
    assert agreements.text_of(got["html"]) == agreements.text_of(TERMS)
    for bad in ({"outside": "<p>You also waive a jury.</p>"}, {"title": "You waive a jury"},
                {"buttons": "<button>I give up my claims</button>"}, {"outside": "<a href='https://x.example/'></a>"},
                {"buttons": "<input type=button value='I give up my claims'>"}):
        assert read(srv, oracle(**bad))["missing"], bad


def test_the_sums_count_every_character_and_link(srv):
    one = sums(read(srv, oracle()))
    for inside in ("<p style='display:none'>Hidden.</p>", "\u00ad", "\u200b", "\u2060", "\ufeff"):
        assert sums(read(srv, oracle(inside=inside)))["text"] != one["text"], repr(inside)
    assert sums(read(srv, oracle(inside="\n\t<br>&nbsp;")))["text"] == one["text"]
    assert sums(read(srv, oracle(inside="<a href='https://x.example/'></a>")))["links"] != one["links"]


def test_the_words_shown_have_a_line_at_each_break_and_the_pictures_words(srv):
    got = read(srv, win(TERMS + "<div>no<br>jury</div><table><tr><th>A1</th><td>B2</td></tr></table>"
                        "<dl><dt>C3</dt><dd>D4</dd></dl><pre>E5</pre><blockquote>F6</blockquote>"
                        "<img src=l.png alt='Example Market' width=80 height=40>"))
    (said,) = got["windows"]
    assert "no\njury\nA1\nB2\nC3\nD4\nE5\nF6" in said and "Example Market" in said, said


def test_the_text_is_the_elements_tags_as_spaces_and_entities_decoded():
    markup = "<div a='1>0'>A&amp;B<br>C&nbsp;&nbsp;\n D<p title=\"x\">E</p></div>"
    assert agreements.text_of(markup) == "A&B C D E"
    got = agreements.digests(" I  agree\n", markup, ["b:2", "a:1", "b:2"])
    sha = lambda x: hashlib.sha256(x.encode()).hexdigest()  # noqa: E731
    assert got == {"label": sha("I agree"), "text": sha("A&B C D E"), "links": sha("a:1\nb:2")}


def test_a_mail_link_written_with_percent_and_a_colon_is_hashed_as_the_browser_gives_it(srv):
    written = "mailto:Email%20Address:%20privacy@example.com"
    got = read(srv, win(TERMS + f"<a href='{written}'>write</a>"))
    assert got["links"] == [written], got["links"]
    assert sums(got)["links"] == hashlib.sha256(written.encode()).hexdigest()


def test_the_shipped_list_reads_and_holds_the_first_entry():
    entries = yaml.safe_load(agreements.KNOWN.read_text(encoding="utf-8"))
    for e in entries:
        assert set(e) == {"label", "text", "links", "covers", "read"} and e["covers"], e
        assert all(len(e[k]) == 64 for k in ("label", "text", "links"))
    label = "I agree with the Terms and Conditions and Applicant Privacy Notice"
    assert entries[0]["label"] == agreements.digests(label, "", [])["label"]
    assert agreements.known(entries[0]) == entries[0]["covers"]
    assert agreements.known({**entries[0], "links": "0" * 64}) is None


def test_the_script_prints_the_sums_the_desk_compares(srv):
    got = sums(read_box(srv, address(extra=LINE)))
    server = Path(__file__).resolve().parents[1]
    saved = server / "tests/fixtures/site/oracle-terms-box.html"
    out = subprocess.run([sys.executable, str(server / "scripts/terms_digest.py"), str(saved), "Terms and Conditions"],
                         capture_output=True, text=True, check=True, timeout=120).stdout
    plain = sums(read_box(srv, address()))
    assert f"label sha256: {got['label']}" in out and f"text sha256: {plain['text']}" in out, out
    assert f"links sha256: {plain['links']}" in out and "missing: False" in out and "mailto:" in out


@pytest.mark.parametrize("where", ["beside", "top"])
@pytest.mark.parametrize("words", ["By clicking Submit you waive your right to a jury trial.",
                                   "By applying you agree that any dispute is decided by binding arbitration."])
def test_words_outside_the_window_that_say_more_is_agreed_to_leave_the_send_to_the_person(srv, listed, where, words):  # noqa: F811
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)
    r, sent, _, _ = drive(srv, extra=LINE, n="2", **{where: f"<p>{words}</p>"})
    assert sent is None and r.status in ("needs_you", "ready"), (r.status, r.look_at, r.log)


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
def test_a_press_on_a_stale_card_keeps_nothing(srv, job_apply_home, listed):  # noqa: F811
    listed(extra=LINE)
    desk = Desk(srv)
    desk.search.update(status="done", at=10**10)
    job = srv.add_job(url=address(extra=LINE), title="Technician", company="Example Market")["job"]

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



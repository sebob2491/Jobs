"""After the desk has ticked terms from memory: what stops its send; the real window's shape; and what in or beside a
window keeps terms from being offered (docs/RULES.md, Notices and attestations)."""

# ruff: noqa: F811
import asyncio
import json

import pytest

from job_apply import agreements, config
from job_apply.desk import Desk
from job_apply.pipeline import Applier

from test_pages_looked_over import quick  # noqa: F401
from test_same_terms import (LINE, address, drive, kept, listed, read_box, run_loop, site_keeps,  # noqa: F401
                             state, stored, until)

pytestmark = pytest.mark.usefixtures("quick")
REAL = "site/oracle-terms-dialog.html"
NAMED = ("<img src=x-none onerror=\"setInterval(()=>{const b=document.getElementById('send');"
         "if(b&&b.textContent!='%s')b.textContent='%s'},20)\">")
MORE = ("document.querySelector('#more').insertAdjacentHTML('beforeend',"
        "'<p>I agree that any dispute is decided by binding arbitration.</p>')")


def on_a_job(srv, url, act, submit=True):
    job = srv.add_job(url=url, title="Technician", company="Example Market")["job"]
    desk = Desk(srv)
    desk.applier.auto_submit = True

    async def go():
        await srv.browser.page()
        await site_keeps(srv, {"sent": "null"})
        desk.applier.start()
        try:
            r = desk.applier.enqueue(job["id"], submit=submit)

            def done():
                return r.status not in ("queued", "running") and r.job_id not in desk.applier._slots
            out = await act(desk, r, done, job["id"])
            return r, json.loads((await stored(r)).get("sent") or "null"), out
        finally:
            await desk.applier.stop()
    return run_loop(go())


def forget_all():
    for a in agreements.listed():
        agreements.forget(a["id"])


def ticked(r):
    return any("same terms" in x for x in r.log)


@pytest.mark.parametrize("button", ["Continue", "Next"])
def test_forgotten_before_a_last_step_that_isnt_called_submit(srv, listed, button):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)

    async def act(desk, r, done, jid):
        await until(lambda: ticked(r) or done(), about=state(r))
        forget_all()
        await until(done, about=state(r))

    r, sent, _ = on_a_job(srv, address(extra=LINE, n="3", beside=NAMED % (button, button)), act)
    assert ticked(r) and sent is None and r.status != "submitted", (r.status, r.log)
    assert any("forget" in x for x in r.log), r.log


def test_terms_changed_after_the_tick_are_not_sent(srv, listed):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)

    async def act(desk, r, done, jid):
        await until(done, about=state(r))
        assert r.status == "ready" and ticked(r), (r.status, r.log)
        await r.page.evaluate(MORE)
        desk.applier.submit_now(jid)
        await asyncio.sleep(1)
        await until(done, about=state(r))

    r, sent, _ = on_a_job(srv, address(extra=LINE, n="2", one="1"), act, submit=False)
    assert sent is None and any("terms changed since the desk ticked them" in x for x in r.log), (r.status, r.log)


def test_a_tick_the_person_made_is_left_alone(srv, listed):
    listed(extra=LINE)
    drive(srv, agree=True, extra=LINE)

    async def act(desk, r, done, jid):
        await until(done, about=state(r))
        assert r.status == "ready" and ticked(r), (r.status, r.log)
        for _ in range(2):  # (off, and on again: their own)
            await r.page.click("#sq")
        forget_all()
        await desk.applier.hear(jid)  # (as the desk's Submit does first)
        desk.applier.submit_now(jid)
        await asyncio.sleep(1)
        await until(done, about=state(r))

    r, sent, _ = on_a_job(srv, address(extra=LINE, n="4", one="1"), act, submit=False)
    assert sent and sent["agreed"] and not any("forget" in x for x in r.log), (r.status, sent, r.reason, r.log[-4:])


def test_the_real_windows_shape(srv, listed):
    listed(page=REAL, extra=LINE)
    r, sent, asked, _ = drive(srv, page=REAL, agree=True, extra=LINE)
    assert asked[0]["next_time"] == "Example Market" and sent["agreed"] and len(kept()) == 1, (asked, sent)
    r, sent, asked, _ = drive(srv, page=REAL, extra=LINE, n="2")
    assert not asked and ticked(r) and sent["agreed"], (r.status, asked, r.log)

    async def window():
        return (await stored(r)).get("window")
    assert run_loop(window()) is None  # (never opened, and its "Agree" never pressed)


NEW_WORDS = "By ticking this you also waive a jury trial"
SAID_IN = {
    "the label": "document.querySelector('label[for=legal-disclaimer-checkbox]').title=T",
    "the link": "document.getElementById('legal-disclaimer-link').title=T",
    "the window's name": "document.getElementById('ui-id-9').setAttribute('aria-label',T)",
    "a small picture": "{const i=new Image(16,16);i.alt=T;document.querySelector('#ui-id-9 h1').after(i)}",
    "its Agree": "document.querySelector('.app-dialog__footer-button').title=T",
}


@pytest.mark.parametrize("where", SAID_IN)
def test_new_words_in_a_tooltip_are_never_agreed_to_from_memory(srv, listed, where):
    """(the last look: in none of the sums, they were agreed to as "these same terms" and sent)"""
    listed(page=REAL, extra=LINE)
    drive(srv, page=REAL, agree=True, extra=LINE)
    act = SAID_IN[where].replace("T", f"'{NEW_WORDS}'") if "T" in SAID_IN[where] else ""
    r, sent, asked, _ = drive(srv, page=REAL, extra=LINE, n="2",
                              beside=f'<img src=x-none style="display:none" onerror="{act}">')
    assert not any("same terms" in line for line in r.log), r.log


def test_a_forget_after_the_last_look_still_holds_the_send(srv, listed, monkeypatch):
    listed(page=REAL, extra=LINE)
    drive(srv, page=REAL, agree=True, extra=LINE)
    real = Applier._last_looked_over

    async def looked(self, run, own):
        out = await real(self, run, own)
        (config.home() / "agreements.json").write_text("[]", encoding="utf-8")
        return out
    monkeypatch.setattr(Applier, "_last_looked_over", looked)
    r, sent, _, _ = drive(srv, page=REAL, extra=LINE, n="2")
    assert sent is None and r.status != "submitted", (r.status, sent, r.log)


def box(link="Terms and Conditions and Applicant Privacy Notice", rest="", title=None, btns="<button>Agree</button>",
        head="", body="", outer=("", ""), style="", attrs="", inside=""):
    title = title or "Terms and Conditions and Applicant Privacy Notice"
    words = "<p>I authorize my past employers and references to give information about me to the Company.</p>" * 6
    return (f"{style}<form><label for=agree>I agree with the <a href='#'>{link}</a>{rest}</label>"
            f"<input type=checkbox id=agree required {attrs}></form>{outer[0]}<div role=dialog style='display:none'>"
            f"<div>{head}<h2>{title}</h2></div><div class='app-dialog__content basic-formatter'>{words}{body}</div>"
            f"<div>{btns}</div>{inside}</div>{outer[1]}")


def got_of(srv, html):
    return read_box(srv, address("site/steps.html", plan="words"), "#agree", html)


CUSTOM = "<script>customElements.define('oj-x', class extends HTMLElement {})</script>"
FINE = {
    "nested in a modal": box(outer=("<div class=modal aria-modal=true>", "</div>")),
    "Decline, Close dialog, Cancel": box(btns="<button>I Agree</button><button>Decline</button>"
                                         "<button>Close dialog</button><button>Cancel</button>"),
    "an icon in the background": box(head="<i style='display:inline-block;width:16px;height:16px;"
                                          "background-image:url(x.svg)'></i>"),
    "an icon before the label": box(style="<style>label::before{content:'';background-image:url(c.svg)}</style>"),
    "a 1 pixel picture": box(head="<img width=1 height=1 src=x.gif>"),
    "an empty custom element": CUSTOM + box(head="<oj-x></oj-x>"),
    "the link holds part of the label": box(link="Terms and Conditions", rest=" and Applicant Privacy Notice"),
    "a short tooltip outside": box(head="<span title='Opens the terms in a new window'></span>"),
    "a tooltip among the terms saying its words": box(body="<span title='past employers'>more</span>"),
}
NOT = {
    "two letters before": box(style="<style>label::after{content:'no'}</style>"),
    "words drawn around the box": box(style="<style>body::after{content:'and you waive a jury trial'}</style>"),
    "two letters among the terms": box(style="<style>.basic-formatter p::after{content:'I waive'}</style>"),
    "a tooltip outside": box(head="<span title='You waive all claims'></span>"),
    "a tooltip on a label that is the whole agreement": (
        "<form><label for=agree title='You waive all claims'>" + "I let past employers give references. " * 8
        + "</label><input type=checkbox id=agree required></form>"),
    "a tooltip among the terms": box(body="<span title='You waive all claims'>more</span>"),
    "a name among the terms": box(body="<span aria-label='You waive all claims'>more</span>"),
    "a name on the box": box(attrs="title='You waive all claims'"),
    "other words beside": box(head="<p>Job application</p>"),
    "words in the outer window": box(outer=("<div class=modal>Also this", "</div>")),
}


@pytest.mark.parametrize("what", sorted(FINE))
def test_what_the_window_may_have(srv, what):
    got = got_of(srv, FINE[what])
    assert not got["missing"] and len(got["windows"]) == 1, got


@pytest.mark.parametrize("what", sorted(NOT))
def test_what_keeps_them_from_being_offered(srv, what):
    assert got_of(srv, NOT[what])["missing"]


def test_a_part_label_is_offered_only_where_listed(srv):
    assert got_of(srv, box(link="Terms and Conditions", rest=" and Applicant Privacy Notice",
                           title="Terms and Conditions"))["part"]


def test_a_file_that_cannot_be_opened_loses_nothing(job_apply_home, monkeypatch):
    agreements.add("p", "E", "L", "s1")
    path = config.home() / agreements.FILE
    real = type(path).read_text

    def locked(self, *a, **kw):
        if self.name == agreements.FILE:
            raise PermissionError(13, "in use")
        return real(self, *a, **kw)
    monkeypatch.setattr(type(path), "read_text", locked)
    with pytest.raises(OSError):
        agreements.add("p", "E", "L", "s2")
    with pytest.raises(OSError):
        agreements.forget(agreements.entry_id({"place": "p", "sha": "s1"}))
    monkeypatch.setattr(type(path), "read_text", real)
    assert len(agreements.listed()) == 1


@pytest.mark.parametrize("raw", ["[" * 200000,
                                 '[{"place":"p","sha":"\\ud800","employer":"e","on":"2027-01-01","about":"a"}]'],
                         ids=["deep", "surrogate"])
def test_a_broken_file_is_none(job_apply_home, raw):
    path = config.home() / agreements.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw, encoding="utf-8")
    assert agreements.listed() == []


@pytest.mark.parametrize("raw", ["[" * 5000, "- {label: a, text: b, links: c, read: 1}",
                                 "- {label: a, text: b, links: c, read: 1, covers: []}"])
def test_a_list_entry_without_covers_is_none(monkeypatch, tmp_path, raw):
    path = tmp_path / "known.yaml"
    path.write_text(raw, encoding="utf-8")
    monkeypatch.setattr(agreements, "KNOWN", path)
    assert agreements.known({"label": "a", "text": "b", "links": "c"}) is None

"""Phenom's newer form says "Continue" on every step, and the last one's sends the application (Michaels, live, Dec 25
2026: pressed as a step, in practice mode). Once the page reader says that a button `sends` (formjs.PHFF_JS), it is the
application's Submit wherever the desk looks at it; and in practice mode the browser itself refuses a request that says
it is the last step (browser_lock.py). A button that becomes the application's Submit while a press on it waits is not
pressed either (a page that keeps one button for all its steps)."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time
from pathlib import Path

import pytest
from job_apply import pipeline, pipeline_sending
from job_apply.browser import BrowserSession, SubmitBlocked
from job_apply.pipeline import Applier, Run, pick_next
from test_pipeline import run, state, until

SITE = Path(__file__).parent / "fixtures" / "site"


def button(sends: str = "") -> dict:
    return {"id": "f0-1", "text": "Continue", **({"sends": sends, "is_submit": True} if sends else {})}


# ------------------------------------------------------------------ the button that sends
def test_a_button_that_sends_or_may_is_never_a_step():
    assert pick_next([button()], in_form=True) is not None
    for sends in ("last", "unknown"):
        assert pick_next([button(sends)], in_form=True) is None
        assert pipeline_sending.its_submit({"actions": [button(sends)]})["id"] == "f0-1"


def test_the_click_tool_leaves_it_to_submit_application():
    info = {"label": "Continue Continue", "text": "Continue", "formSubmit": False}
    BrowserSession._check_clickable({**info, "sends": ""})
    with pytest.raises(SubmitBlocked, match="sends the application: it's the last step's button.*submit_application"):
        BrowserSession._check_clickable({**info, "sends": "last"})
    with pytest.raises(SubmitBlocked, match="doesn't say whether another step follows.*submit_application"):
        BrowserSession._check_clickable({**info, "sends": "unknown"})


@pytest.mark.parametrize("sends, words", [
    ("last", "Filled and waiting on its last page, whose “Continue” sends the application."),
    ("unknown", "Filled and waiting on a page whose “Continue” may send the application (the site doesn't say whether "
                "another step follows)."),
])
def test_the_ready_card_says_what_its_continue_does(srv, sends, words):
    job = srv.add_job(url="https://jobs.example.com/1", title="Technician", company="Example Fab")["job"]
    r = Run(job["id"], "Technician", "Example Fab")
    Applier(srv)._call_ready(r, {"actions": [button(sends)], "fields": [], "url": "https://jobs.example.com/1"}, False)
    assert r.status == "ready" and r.reason.startswith(words) and r.reason.endswith("then press Submit."), r.reason


def test_submit_for_me_leaves_one_that_only_may_send():
    def looks(sends):
        return [(look.code, look.said()) for look in pipeline_sending._as_its_sent({"actions": [button(sends)]}, "")]

    assert looks("last") == []
    assert looks("unknown") == [("may_send", "its “Continue” may send the application: the page doesn't say whether "
                                             "another step follows")]


def test_each_step_is_waited_on_for_what_it_says_of_itself(srv, monkeypatch):
    """Michaels' steps share one address and heading (the job's title): a step whose place isn't said yet is waited on,
    though one before it was."""
    waited: list[str] = []
    applier, r, ps = Applier(srv), Run(1, "Technician", "Example Fab"), pipeline._Pass(0.0)

    async def look(step):
        def field(label):
            return {"id": label, "label": label, "kind": "text", "value": "x"}

        async def told(_):
            waited.append(step)
            return True

        async def submits():
            return [button("unknown")]

        data = {"url": "https://jobs.example.com/apply", "headings": ["Technician"], "fields": [field(step)],
                "actions": [button("unknown")]}
        monkeypatch.setattr(applier, "_step_told", told)
        monkeypatch.setattr(srv.browser, "find_submit", submits)
        return await applier._pick_action(r, ps, pipeline._Lap(data, "", "form", None, None, False))

    for step in ("First Name", "Work Experience Title"):
        assert run(look(step)) is pipeline._Then.AGAIN
    assert waited == ["First Name", "Work Experience Title"]


# ------------------------------------------------------------------ practice mode's lock
WIDGETS = {"ddoKey": "getWorkflowNextAction", "actionContext": {"formData": {"city": "Mesa", "isLastStep": True}}}


@pytest.mark.parametrize("body, last", [
    (json.dumps({"isLastStep": True}), True),
    (json.dumps(WIDGETS), True),
    (json.dumps({"payload": json.dumps(WIDGETS)}), True),  # (JSON in a JSON string)
    ("city=Mesa&isLastStep=true", True),
    ("data=%7B%22isLastStep%22%3Atrue%7D", True),
    ('--x\r\nContent-Disposition: form-data; name="isLastStep"\r\n\r\ntrue\r\n--x--', True),
    (json.dumps({"isLastStep": False, "isFirstStep": True}), False),
    (json.dumps({"ddoKey": "refineSearch"}), False),
    ("", False),
])
def test_a_request_that_says_it_is_the_last_step_is_told(body, last):
    from job_apply.browser_lock import says_last_step

    assert says_last_step(body) == last


def posts_from_a_phenom_page(srv, monkeypatch, practice: bool):
    """One of Phenom's pages (a saved one, made up) opened as a job's, then a step and the last step posted from it:
    what reached the site, the job's Run and whether the tab had the lock on it."""
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1" if practice else "")
    got: list[tuple[str, bool]] = []

    class Site(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=str(SITE))

        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            got.append((self.path, "true" in json.dumps(body)))
            self.send_response(200)
            self.end_headers()

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    applier, r = Applier(srv), Run(1, "Technician", "Example Fab")

    async def go():
        tab = r.page = await srv.browser.page()
        applier.runs[1] = r
        await tab.goto(f"http://127.0.0.1:{site.server_port}/phenom-rows-fewer-jobs.html")
        await srv.browser.read_again()
        for path in ("/widgets", "/applySubmit"):
            for last in (False, True):
                await tab.evaluate("([path, body]) => fetch(path, {method: 'POST', body}).then(() => 1, () => 0)",
                                   [path, json.dumps({"formData": {"isLastStep": last}})])
        return tab.context in srv.browser._locked

    try:
        locked = run(go())
    finally:
        site.shutdown()
    return got, r, locked


def test_practice_modes_browser_refuses_the_last_steps_send(srv, monkeypatch):
    got, r, locked = posts_from_a_phenom_page(srv, monkeypatch, practice=True)
    assert locked and got == [("/widgets", False), ("/applySubmit", False)], got
    assert r.sends_refused == ["127.0.0.1/widgets", "127.0.0.1/applySubmit"]
    assert len([line for line in r.log if "refused it. Nothing was sent" in line]) == 2, r.log


def test_with_practice_mode_off_nothing_is_intercepted(srv, monkeypatch):
    got, r, locked = posts_from_a_phenom_page(srv, monkeypatch, practice=False)
    assert not locked and len(got) == 4 and r.sends_refused == [], (got, r.log)


POSTS = """JSON.stringify({ddoKey: 'applySubmit', formData: {isLastStep: true}})"""
FROM_ANOTHER_WINDOW = {
    "a form into a new tab": """(() => { const f = document.createElement('form'); f.method = 'post';
        f.target = '_blank'; f.action = '/applySubmit'; f.innerHTML = '<input name=isLastStep value=true>';
        document.body.append(f);
        f.submit(); })()""",
    "a window it opened": f"""(() => {{ const w = window.open('/phenom-rows-fewer-jobs.html');
        w.onload = () => w.fetch('/applySubmit', {{method: 'POST', body: {POSTS}}}); }})()""",
}


@pytest.mark.parametrize("way", FROM_ANOTHER_WINDOW)
def test_nor_is_a_send_from_a_window_the_page_opens(srv, monkeypatch, way):
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    site, got, at = serve({})
    applier, r = Applier(srv), Run(1, "Technician", "Example Fab")

    async def go():
        r.page = await srv.browser.page()
        applier.runs[1] = r
        await r.page.goto(f"{at}/phenom-rows-fewer-jobs.html")
        await srv.browser.read_again()
        await r.page.evaluate("(way) => { (0, eval)(way); }", FROM_ANOTHER_WINDOW[way])
        for _ in range(60):
            if r.sends_refused or got:
                break
            await asyncio.sleep(0.05)

    try:
        run(go())
    finally:
        site.shutdown()
    assert got == [] and r.sends_refused == ["127.0.0.1/applySubmit"], (got, r.log)


# ------------------------------------------------------------------ one button for every step, and a step saved slowly
FORM = """<!doctype html><title>Apply</title>
<style>#over{display:none;position:fixed;inset:0;background:#fff9;z-index:9}</style>
<main><h1>Technician</h1><h2 id=h>Your details</h2><div id=b><label for=n>First name*</label><input id=n required></div>
<button type=button id=next>Continue</button></main><div id=over></div><script>
let step = 1; const next = document.getElementById('next'), over = document.getElementById('over');
next.onclick = async () => {
  if (step == 2) {
    await fetch('/sent', {method: 'POST'}); document.body.innerHTML = '<h1>Thank you for applying</h1>'; return;
  }
  if (!n.value) return;
  over.style.display = 'block'; await fetch('/save', {method: 'POST'}); step = 2;
  h.textContent = 'Review'; b.innerHTML = '<p>First name: Alex</p>'; next.textContent = 'Submit application';
  over.style.display = 'none';
};
</script>"""
JOB = "<h1>Technician</h1><p>" + "words " * 80 + '</p><a href="/apply"><button>Apply now</button></a>'


def serve(pages: dict[str, str], slow: float = 0):
    """A site of these pages (and the fixtures' made-up ones): it, what's posted to it, and its address. A step's save
    (/save) takes `slow` seconds."""
    got: list[str] = []

    class Site(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=str(SITE))

        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            got.append(self.path)
            if self.path == "/save":
                time.sleep(slow)
            self.send_response(200)
            self.end_headers()

        def do_GET(self):
            if self.path not in pages:
                return super().do_GET()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(pages[self.path].encode())

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    return site, got, f"http://127.0.0.1:{site.server_port}"


def test_a_press_that_waited_is_taken_back_where_the_button_became_the_submit(srv):
    site, got, at = serve({"/apply": FORM.replace("if (!n.value) return;", "")}, slow=1.5)

    async def go():
        await srv.browser.goto(f"{at}/apply")
        button = next(a for a in (await srv.browser.read_again())["actions"] if a["text"] == "Continue")
        tab = await srv.browser.page()
        await tab.evaluate("document.getElementById('next').click()")  # (its step is being saved, a cover over it)
        with pytest.raises(KeyError, match="nothing was pressed"):
            await srv.browser.click(button["id"])
        there = await tab.inner_text("#next")
        # (looked at again, it's the Submit it is; and a button that stayed as it was is pressed as ever)
        with pytest.raises(SubmitBlocked):
            await srv.browser.click(button["id"])
        await tab.set_content("<button type=button onclick=\"this.textContent='Pressed'\">Continue</button>")
        await srv.browser.click("Continue")
        return there, await tab.inner_text("button")

    try:
        there, pressed = run(go())
    finally:
        site.shutdown()
    assert (there, pressed, got) == ("Submit application", "Pressed", ["/save"])


def test_a_button_whose_words_stay_while_what_it_does_changes_is_not_pressed(srv):
    """Phenom's newer form: "Continue" on every step. The press is judged by what the button does too."""
    from job_apply.formjs import CLICK_AS_JS, ELEMENT_INFO_JS

    async def go():
        tab = await srv.browser.page()
        await tab.set_content("<button type=button onclick='window.pressed=1'>Continue</button>")
        button = tab.locator("button")
        was = await button.evaluate(ELEMENT_INFO_JS)
        refused = await button.evaluate(CLICK_AS_JS, {"info": {**was, "sends": "last"}})
        with pytest.raises(KeyError):
            await srv.browser._press_as_it_was(tab, button, {"info": {**was, "sends": "last"}})
        never = await tab.evaluate("window.pressed")
        await srv.browser._press_as_it_was(tab, button, {"info": {**was, "text": "Continue ..."}})  # (a spinner's dots)
        return refused, never, await tab.evaluate("window.pressed")

    assert run(go()) == (False, None, 1)


@pytest.mark.slow
@pytest.mark.real_waits
def test_the_desk_never_sends_with_a_step_pressed_again(srv):
    """A step saved in 9 seconds: the desk takes the page for one that stayed, and presses its Continue again."""
    site, got, at = serve({"/apply": FORM, "/job/1": JOB}, slow=9)
    job = srv.add_job(url=f"{at}/job/1", title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = False

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    try:
        r = run(go())
    finally:
        site.shutdown()
    assert (r.status, got) == ("ready", ["/save"]), (r.reason, r.log)


# A form of three steps, each with a "Continue" of its own or one for them all, and a cover while one is saved
STEPS = """<!doctype html><title>Apply</title><style>#over{display:none;position:fixed;inset:0;background:#fff9}</style>
<main><h1>Technician</h1><h2 id=h></h2><div id=b></div><button type=button id=next>Continue</button></main>
<div id=over></div><script>
const S = [["Your details", '<label for=n>First name*</label><input id=n required>'],
  ["Additional information", '%s'], ["Review", '<p>First name: Alex</p>']];
let step = 0, next = document.getElementById('next');
const draw = () => { h.textContent = S[step][0]; b.innerHTML = S[step][1];
  if (%s) { const own = next.cloneNode(true); own.removeAttribute('data-ja-id'); own.onclick = next.onclick;
    next.replaceWith(own); next = own; }
  next.textContent = step == 2 ? 'Submit application' : 'Continue'; };
next.onclick = async () => { if ([...b.querySelectorAll('[required]')].some((e) => !e.value)) return;
  if (step == 2) { await fetch('/sent', {method: 'POST'});
    document.body.innerHTML = '<h1>Thank you for applying</h1>'; return; }
  over.style.display = 'block'; await fetch(step ? '/save2' : '/save', {method: 'POST'});
  step++; draw(); over.style.display = 'none'; };
draw();
</script>"""
UNSEEN = "<label><input type=checkbox checked> Send me job alerts by text message</label><label for=q>Highest " \
         "degree*</label><select id=q required><option>Doctorate</option><option>High school</option></select>"


@pytest.mark.slow
@pytest.mark.real_waits
@pytest.mark.parametrize("own", ["false", "true"])
def test_a_step_saved_slowly_is_never_pressed_past_unseen(srv, own):
    """The review of 23d09b1: the first step's second press waited for the cover, and landed on the next step's own
    "Continue": a step the desk never looked at, its ticked sign-up and "Doctorate" sent by "Submit for me"."""
    site, got, at = serve({"/apply": STEPS % (UNSEEN, own), "/job/1": JOB}, slow=7)
    job = srv.add_job(url=f"{at}/job/1", title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    try:
        r = run(go())
    finally:
        site.shutdown()
    assert "/sent" not in got and got[0] == "/save", (r.reason, r.log)
    assert any("Doctorate" in str(look) or "degree" in str(look) for look in [r.look_at, r.questions, r.reason]), r.log


ONE = "<h1>Technician</h1><label>First name <input id=n value=Alex></label><p id=p>Tell us about yourself.</p>" \
      "<button type=button onclick='window.pressed=1'>Continue</button>"


@pytest.mark.parametrize("since, pressed", [
    # (another step: a heading, a box, a question, an agreement, an emptied form of the same boxes, another address)
    ("document.querySelector('h1').textContent = 'Notice'", False),
    ("document.body.insertAdjacentHTML('beforeend', '<label><input type=checkbox checked> Text me</label>')", False),
    ("p.textContent = 'Are you over 18?'", False),
    ("p.insertAdjacentHTML('afterend', '<p>Any dispute between you and Example Fab goes to binding arbitration, and "
     "you waive a trial by jury.</p>')", False),
    ("n.value = ''", False),
    ("location.hash = '#/step/2'", False),
    ("n.parentElement.remove()", False),
    # (the same one: a spinner, a toast, a tooltip, a count, more of the button's words, a box drawn again)
    ("p.textContent = 'Saving...'", True),
    ("document.body.insertAdjacentHTML('beforeend', '<div role=status>Your answers so far were saved, and you can come "
     "back to them later from your candidate home on any computer.</div>')", True),
    ("document.querySelector('button').textContent = 'Continue to the next step'", True),
    ("document.querySelector('button').textContent = 'Continue and submit'", False),
    ("n.outerHTML = n.outerHTML", True),
    ("p.textContent = 'Tell us about yourself. 3 of 4000'", True),
])
def test_a_press_lands_only_on_the_step_it_was_decided_on(srv, since, pressed):
    from job_apply.browser import decided_on

    async def go():
        tab = await srv.browser.page()
        await tab.set_content(ONE)
        data = await srv.browser.read_again()
        button = next(a for a in data["actions"] if a["text"] == "Continue")
        await tab.evaluate(f"() => {{ {since} }}")
        mark = decided_on.set(data["reading"])
        try:
            await srv.browser.click(button["id"])
        except (KeyError, SubmitBlocked):
            pass
        finally:
            decided_on.reset(mark)
        there = await tab.evaluate("!!window.pressed")
        await tab.evaluate("window.pressed = 0")
        if "submit" not in since:  # (and read again, any of them is pressed)
            data = await srv.browser.read_again()
            await srv.browser.click(next(a for a in data["actions"] if a["text"].startswith("Continue"))["id"])
            assert await tab.evaluate("!!window.pressed")
        return there

    assert run(go()) is pressed


def test_a_refusal_already_said_stops_no_later_press(srv, monkeypatch):
    """A send refused while practice mode was on is no word on a press made once it's off."""
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "")
    site, got, at = serve({"/apply": FORM, "/job/1": JOB})
    job = srv.add_job(url=f"{at}/job/1", title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = False

    async def go():
        r = applier.enqueue(job["id"])
        r.sends_refused.append("jobs.example.com/widgets")
        applier.start()
        try:
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    try:
        r = run(go())
    finally:
        site.shutdown()
    assert (r.status, got) == ("ready", ["/save"]), (r.code, r.reason)


@pytest.mark.parametrize("sends", ["unknown", "last", ""])
def test_a_submit_that_went_on_to_another_step_is_told_whatever_step_it_is(srv, monkeypatch, sends):
    def step(label, sends):
        return {"fields": [{"id": label, "label": label, "kind": "text", "value": ""}], "actions": [button(sends)],
                "headings": ["Technician"], "url": "https://jobs.example.com/apply"}

    applier = Applier(srv)

    async def look(**_):
        return step("Work Experience Title", sends), "Work Experience"

    monkeypatch.setattr(applier, "_look", look)
    assert run(applier._went_to_a_step(step("First Name", "unknown")))
    assert not run(applier._went_to_a_step(step("Work Experience Title", "unknown")))  # (the same step, still)


EARLIER = '{"confirmed": false, "page": "https://jobs.example.com/apply"}'


@pytest.mark.parametrize("earlier", [None, EARLIER])
@pytest.mark.parametrize("after, sent", [
    ({"label": "Work Experience Title", "sends": "unknown"}, False),
    ({"label": "Work Experience Title", "sends": ""}, False),
    ({"label": "Work Experience Title", "sends": "", "says": "Thank you for applying. A few more questions:"}, True),
    ({"label": "Sign up for job alerts", "sends": ""}, True),
    ({"label": "How was it?", "sends": "", "press": "Submit"}, True),
    # (the posting it went back to at the same address, with the ways in to it and its alerts: the review of 23d09b1)
    ({"label": "Email", "sends": "", "press": "Apply Now"}, True),
    ({"label": "Get alerts for jobs like this", "sends": "", "press": "Next"}, True),
    ({"label": "How was it?", "sends": "", "at": "https://survey.example.org/1"}, True),
])
def test_a_submit_the_page_proves_went_to_a_step_is_not_recorded_as_one_that_may_have_gone(srv, monkeypatch, after,
                                                                                            sent, earlier):
    def step(label, sends, at="https://jobs.example.com/apply", press="Continue"):
        return {"fields": [{"id": label, "label": label, "kind": "text", "value": ""}],
                "actions": [{**button(sends), "text": press, **({"is_submit": True} if press == "Submit" else {})}],
                "headings": ["Technician"], "url": at}

    job = srv.add_job(url="https://jobs.example.com/1", title="Technician", company="Example Fab")["job"]
    record = Path(job["folder"]) / "submission.json"
    if earlier:  # (a press of an earlier day, which may still have gone)
        record.write_text(earlier, encoding="utf-8")
    applier, pressed = Applier(srv), []
    r = applier.runs[job["id"]] = Run(job["id"], "Technician", "Example Fab")

    async def submit_application(**_):
        pressed.append(1)
        srv.tracker().update(job["id"], note="pressed Submit; no confirmation showed")
        record.write_text(json.dumps({"confirmed": False, "url": "https://jobs.example.com/apply"}), encoding="utf-8")
        return {"submitted": True, "confirmed": False, "errors": []}

    async def inspect_form(**_):
        return step("First Name", "unknown")

    async def look(*_, **__):
        said = {k: v for k, v in after.items() if k != "says"}
        return step(**said), after.get("says", "Work Experience")

    async def find_submit():
        return []

    monkeypatch.setattr(srv, "submit_application", submit_application)
    monkeypatch.setattr(srv, "inspect_form", inspect_form)
    monkeypatch.setattr(srv.browser, "find_submit", find_submit)
    monkeypatch.setattr(srv.browser, "use_tab", lambda page: True)
    monkeypatch.setattr(applier, "_look", look)
    run(applier._submit(r))
    assert pressed and r.code == ("check_submit" if sent else "not_submitted"), r.reason
    now = record.read_text(encoding="utf-8") if record.exists() else None
    assert now == earlier if not sent else now and now != earlier
    assert applier._press_recorded(srv.tracker().get(job["id"])) == bool(sent or earlier)
    assert r.pressed_before == sent
    if not sent:  # (and a later press that shows nothing still counts)
        assert srv.tracker().events(job["id"])[-1]["note"] == pipeline.ONLY_A_STEP
        srv.tracker().update(job["id"], note="pressed Submit; no confirmation showed")
        assert applier._press_recorded(srv.tracker().get(job["id"]))


def test_the_button_reader_is_in_both_scripts_that_judge_a_button():
    from job_apply.formjs import ELEMENT_INFO_JS, EXTRACT_JS

    assert all("const phffSends" in js and "/*PHFF*/" not in js for js in (EXTRACT_JS, ELEMENT_INFO_JS))
    assert pipeline.PHENOM_STEP_WAIT > pipeline.PHENOM_STEP_LOOK

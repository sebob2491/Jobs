""""The page it stopped on": what a stopped job's card shows of its page."""

import json

import pytest
from conftest import fixture_url, open_desk, person_browser, run
from test_desk_settings import _client
from test_pipeline import state, until

from job_apply import config, page_view, pipeline
from job_apply.desk import Desk


def _stopped(srv, monkeypatch, after):
    """The fixture page driven until the job stops, then `after(desk, client, run)` on the running desk."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    job = srv.add_job(url=fixture_url("site/stopped-page.html"), title="Lab Technician", company="Example Works")["job"]
    desk = Desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            r = desk.applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            async with _client(desk) as c:
                c.headers["x-desk-token"] = desk.token
                return await after(desk, c, r)
        finally:
            await desk.applier.stop()
            await desk.stop()

    return run(go())


async def _marked_wrong(desk, r, *selectors):
    """The page marks these boxes wrong after the desk stopped, and is read again."""
    await until(lambda: r.page_view is not None, about=state(r))
    for selector in selectors:
        await r.page.eval_on_selector_all(selector, 
                                          "(all) => all.forEach((e) => e.setAttribute('aria-invalid', 'true'))")
    await desk.applier._read_page_view(r)


def _boxes(got):
    return {b["question"]: b for b in got["boxes"]}


def _box(got, words):
    return next(b for q, b in _boxes(got).items() if words in q)


def test_the_fold_shows_every_box_in_order_and_no_answer(srv, monkeypatch):
    async def after(desk, c, r):
        await until(lambda: r.page_view is not None, about=state(r))
        await r.page.fill("#nick", "Zed Quibbleton")  # (what a box holds is never shown)
        await _marked_wrong(desk, r, "#vet")
        got = (await c.get(f"/api/page/{r.job_id}")).json()
        state_said = (await c.get("/api/state")).text
        return got, state_said

    got, state_said = _stopped(srv, monkeypatch, after)
    assert got["headings"] == ["Your application"] and got["errors"] == ["Enter a start date"], got
    asked = [b["question"].split(" (")[0].rstrip(" *") for b in got["boxes"]]
    assert asked == ["First name", "Badge color", "What should we call you?", "Which shifts can you work?",
                     "Earliest start date", "Portal password", "Signature", "I agree to the terms and conditions, "
                     "including arbitration", "Social Security number", "Veteran status",
                     "By typing my name, I certify that my answers are true", "Signature of agreement"], asked
    assert _box(got, "Badge color") == {**_box(got, "Badge color"), "kind": "list", "required": True,
                                        "state": "empty", "choices": ["Select a color", "Blue", "Green"],
                                        "asked": True}
    assert _box(got, "shifts")["kind"] == "pick any" and _box(got, "shifts")["choices"] == ["Days", "Nights"]
    assert _box(got, "start date")["state"] == "the site says: Enter a start date"
    assert _box(got, "call you")["state"] == "filled" and _box(got, "First name")["state"] == "filled"
    said = json.dumps(got)
    assert "Quibbleton" not in said and "Quibbleton" not in state_said
    first = config.Profile.load().get("personal.first_name")
    assert not first or first not in said
    assert "page_view" not in state_said
    for words in ("Portal password", "terms and conditions", "Social Security"):
        assert _box(got, words)["mine"] == "yours to do in the application window", got
    assert _box(got, "Veteran")["mine"] == "yours to answer" and not _box(got, "shifts")["mine"]
    for words in ("certify that my answers", "Signature of agreement"):
        assert _box(got, words)["mine"] == "yours to do in the application window", got
    assert not any("answer" in b for b in got["boxes"]) and "url" not in got and "note" not in got, got


def test_the_cards_fold_shows_the_page_and_has_no_button(srv, monkeypatch):
    async def after(desk, c, r):
        await _marked_wrong(desk, r, "#nick", "#vet", "[name=shift]")
        async with person_browser() as browser:
            page = await browser.new_page(viewport={"width": 1280, "height": 1000})
            page.set_default_timeout(8000)
            await open_desk(page, desk, "home")
            fold = f'details[data-page="{r.job_id}"]'
            card = f'[data-task="{r.job_id}"]'
            if not await page.is_visible(fold):
                await page.click(f"{card} [data-card-open], {card} .trow")
            closed = await page.evaluate("(s) => document.querySelector(s).open", fold)
            await page.click(f"{fold} > summary")
            await page.wait_for_selector(f"{fold} li")
            words = await page.inner_text(fold)
            buttons = await page.locator(f"{fold} button").count()
            posted = (await c.post(f"/api/page/{r.job_id}", json={"box": "f1"})).status_code
            assert buttons == 0 and posted == 405, (buttons, posted)
            return closed, words

    closed, words = _stopped(srv, monkeypatch, after)
    assert closed is False
    for said in ("Your application", "Enter a start date", "Badge color", "choices: Days; Nights",
                 "yours to do in the application window", "yours to answer"):
        assert said in words, words


def _field(label, fid, extra=""):
    return f'<p><label for="{fid}">{label}</label><input id="{fid}" required {extra}></p>'


def _view_of(srv, path, need="questions", once=None):
    """The view of the page at `path`, as a job stopped on it would keep it."""
    job = srv.add_job(url=path.as_uri(), title="Lab Technician", company="Example Works")["job"]
    desk = Desk(srv)

    async def go():
        await srv.browser.goto(path.as_uri())
        r = pipeline.Run(job["id"], status="needs_you", need=need, page=await srv.browser.page())
        r.once.update(once or {})
        await desk.applier._read_page_view(r)
        return r.page_view

    return run(go())


def _look(srv, tmp_path, body, need="questions", once=None):
    """The view of a page holding `body`."""
    path = tmp_path / "look.html"
    path.write_text(f'<!doctype html><html><body>{body}</body></html>', encoding="utf-8")
    return _view_of(srv, path, need, once)


def test_a_wrong_password_box_leaves_only_other_boxes_messages(srv, tmp_path):
    got = _look(srv, tmp_path, "<form>" + _field(
        "Portal password", "p", 'type="password" value="Hunter2xyz" aria-invalid="true"')
        + '<p role="alert">Hunter2xyz is too short</p><p role="alert">It needs a symbol</p>'
        + _field("Hobby", "h", 'aria-invalid="true" aria-describedby="w"')
        + '<span id="w" role="alert">Enter a hobby</span></form>')
    assert got["errors"] == ["Enter a hobby", "the site refused it"], got


def test_a_name_that_is_a_word_blanks_no_ordinary_one(srv, monkeypatch, tmp_path):
    prof = config.Profile.load()
    prof.data["personal"].update(first_name="Will", last_name="May")
    prof.data["skills"] = ["resume", "Maintenance Technician"]
    monkeypatch.setattr(config.Profile, "load", classmethod(lambda cls: prof))
    got = _look(srv, tmp_path, "<h2>You will need a resume</h2><h2>Maintenance Technician II</h2>"
                               f"<form>{_field('Hobby', 'h')}</form>")
    assert got["headings"] == ["You will need a resume", "Maintenance Technician II"], got


def test_secrets_are_taken_out_of_questions_and_numbers_out_of_headings(srv, tmp_path):
    got = _look(srv, tmp_path, "<h2>445566 is your code</h2><h2>Code: 44 55 66</h2><h2>Your SSN: 987 65 4321</h2>"
                               "<form>" + _field("Is SSN 123-45-6789 yours?", "a") + _field("Is Rexford right?", "b")
                               + "</form>", once={"pet": "Rexford"})
    said = json.dumps([got["headings"], [b["question"] for b in got["boxes"]]])
    for private in ("445566", "44 55 66", "987 65 4321", "123-45-6789", "Rexford"):
        assert private not in said, (private, got)


def test_private_things_are_taken_out_and_ordinary_words_kept(srv, tmp_path):
    html = ('<h1>Your code is 482913</h1><h2>SSN 123-45-6789 on file</h2><h2>Pet Rexford</h2><form>'
            '<p><label for="co">Country</label><select id="co"><option>United States</option></select></p>'
            '<fieldset><legend>Are you authorized to work in the United States?</legend>'
            '<label><input type="radio" name="q">Yes</label></fieldset>'
            + _field("Nationality number", "nn", 'value="AB123456" aria-invalid="true" aria-describedby="e1"')
            + '<span id="e1" role="alert">AB 123 456 is not a valid number</span>'
            + _field("Portal password", "pw",
                     'type="password" value="Hunter2xyz" aria-invalid="true" aria-describedby="e2"')
            + '<span id="e2" role="alert">Hunter2xyz is too short</span></form>')
    got = _look(srv, tmp_path, "<h2>Working in the United States</h2>" + html, once={"pet": "Rexford"})
    said = json.dumps(got)
    for private in ("482913", "123-45-6789", "Rexford", "AB 123 456", "Hunter2xyz", "too short"):
        assert private not in said, (private, got)
    assert "Working in the United States" in got["headings"], got
    assert _box(got, "password")["state"] == "the site says: the site refused it", got


def test_a_code_with_letters_and_an_email_however_cased_are_taken_out(srv, tmp_path):
    email = config.Profile.load().get("personal.email")
    got = _look(srv, tmp_path, f"<h2>Your code is ABCD-1234</h2><h2>Hi {email.upper()}</h2>"
                               f"<form>{_field('Hobby', 'h')}</form>")
    assert got["headings"] == ["Your code is \u2026", "Hi \u2026"], got


def test_a_number_beside_a_code_or_an_id_is_taken_out_of_a_heading(srv, tmp_path):
    got = _look(srv, tmp_path, "<h2>Your one-time PIN: 4410</h2><h2>Use 551 902 to verify</h2>"
                               "<h2>Member ID 99812345</h2><h2>Passport X1234567 is not valid</h2>"
                               "<h2>Zip code 85001 and job code 4471</h2><h2>Dress code 2024 policy</h2>"
                               f"<h2>Experience in 2024</h2><form>{_field('Hobby', 'h')}</form>")
    assert got["headings"] == [
        "Your one-time PIN: \u2026", "Use \u2026 to verify", "Member ID \u2026", "Passport X\u2026 is not valid",
        "Zip code 85001 and job code 4471", "Dress code 2024 policy", "Experience in 2024"], got


def test_a_password_a_heading_or_an_error_repeats_is_taken_out(srv, tmp_path):
    """The page's password box isn't marked wrong, so nothing else ties the message to it; the site's own rules stay."""
    got = _look(srv, tmp_path, "<h2>Your temporary password is Sunny</h2>"
                               "<h2>Password must be at least 8 characters, with 1 number. "
                               "Example Market is hiring</h2>"
                               '<div role="alert" class="error">Password Hunter2!x is too weak</div>'
                               f"<form>{_field('Hobby', 'h')}</form>")
    assert got["headings"] == ["Your temporary password is \u2026", "Password must be at least 8 characters, with 1 "
                               "number. Example Market is hiring"], got
    assert "Hunter2" not in str(got) and "is too weak" in str(got["errors"]), got


def test_codes_ids_and_account_numbers_are_taken_out_of_headings_and_errors(srv, tmp_path):
    says = ["Your OTP is 662910", "Access code: HJKLMN", "Your code: ABCDEF", "Your access key is Q7X9PL",
            "SSN 512.44.9981", "Tax ID 12-3456789", "Bank account 99887766"]
    got = _look(srv, tmp_path, "".join(f"<h2>{w}</h2>" for w in says)
                + "".join(f'<p role="alert" class="error">{w} is invalid</p>' for w in says)
                + f"<form>{_field('Hobby', 'h')}</form>")
    said = json.dumps([got["headings"], got["errors"]])
    for private in ("662910", "HJKLMN", "ABCDEF", "Q7X9PL", "9981", "3456789", "99887766"):
        assert private not in said, (private, got)
    assert len(got["headings"]) == 7, got


def test_a_password_in_the_heading_after_the_one_that_names_it_is_taken_out(srv, tmp_path):
    got = _look(srv, tmp_path, "<h2>Your password is:</h2><h2>Blue-Cat8</h2><h2>Your access code:</h2>"
                               f"<h2>HJKLMN</h2><h2>Tell us about you</h2><form>{_field('Hobby', 'h')}</form>")
    assert got["headings"] == ["Your password is:", "\u2026", "Your access code:", "\u2026", "Tell us about you"], got


def test_ordinary_headings_beside_a_code_are_kept(srv, tmp_path):
    says = ["Enter the code: it is required", "Your code is required", "Zip code: 85001"]
    got = _look(srv, tmp_path, "".join(f"<h2>{w}</h2>" for w in says) + f"<form>{_field('Hobby', 'h')}</form>")
    assert got["headings"] == says, got


@pytest.mark.parametrize("lang, title", [
    ("es", "Your application"), ("", "Su contraseña temporal es Azul-Casa7"),
    ("en", "Ihr Passwort ist Blau-Haus7")])
def test_a_page_that_is_not_in_english_shows_only_its_boxes(srv, tmp_path, lang, title):
    path = tmp_path / "otra.html"
    path.write_text(f'<!doctype html><html lang="{lang}"><body><h2>{title}</h2><form>'
                    '<p role="alert" class="error">Clave Azul-Casa7 no vale</p>'
                    '<p><label for="h">Ciudad</label><input id="h" required aria-invalid="true" '
                    'aria-describedby="e"><span id="e" role="alert">Azul-Casa7 no vale</span></p></form></body></html>',
                    encoding="utf-8")
    got = _view_of(srv, path)
    assert got["headings"] == [] and got["errors"] == [], got
    assert got["note"] == page_view.NOT_ENGLISH and "Azul" not in json.dumps(got), got
    assert [b["state"] for b in got["boxes"]] == ["the site says it's wrong"], got


def test_an_english_page_that_says_its_language_shows_its_headings(srv, tmp_path):
    path = tmp_path / "en.html"
    path.write_text(f'<!doctype html><html lang="en-US"><body><h2>Tell us about your work</h2>'
                    f'<form>{_field("Hobby", "h")}</form></body></html>', encoding="utf-8")
    got = _view_of(srv, path)
    assert got["headings"] == ["Tell us about your work"] and "note" not in got, got

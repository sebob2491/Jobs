"""See what was sent: the picture of the page taken just before Submit, given by the desk for that job alone, behind
the page's key, only on a desk opened on its own, never kept and never in the state. It may show an ID number. Made-up
employers only."""

import json
from pathlib import Path

import pytest
from conftest import browser_available, person_browser, run
from starlette.testclient import TestClient
from test_autopilot import review_page

from job_apply.browser import SubmitBlocked
from job_apply.desk import Desk

_JPEG = b"\xff\xd8\xff\xe0 the page as sent, with 000-00-0000 on it \xff\xd9"


def _sent_job(srv, company: str = "Example Fab", status: str = "applied", picture: bytes | None = _JPEG,
              record: dict | None = None) -> dict:
    t = srv.tracker()
    job, _ = t.upsert({"url": f"https://example.com/{company.replace(' ', '-')}", "title": "Technician",
                       "company": company})
    if status != "saved":
        job = t.update(job["id"], status=status)
    folder = Path(job["folder"])
    folder.mkdir(parents=True, exist_ok=True)
    if picture is not None:
        (folder / "before-submit.jpg").write_bytes(picture)
    if record is None:
        record = {"confirmed": True, "sent_by": "desk"}
    if record:
        (folder / "submission.json").write_text(json.dumps(record), encoding="utf-8")
    return job


def _client(srv, standalone: bool = True) -> tuple[Desk, TestClient]:
    desk = Desk(srv)
    desk.standalone = standalone
    return desk, TestClient(desk.app(), base_url="http://127.0.0.1")


def _get(desk, client, path: str, key: bool = True, host: str | None = None):
    headers = {"x-desk-token": desk.token} if key else {}
    if host:
        headers["host"] = host
    return client.get(path, headers=headers)


@pytest.mark.parametrize("record, by", [({"confirmed": True, "sent_by": "desk"}, "desk"),
                                        ({"confirmed": True, "sent_by": "you"}, "you"),
                                        ({"confirmed": False, "sent_by": "desk"}, "desk-unconfirmed"),
                                        ({"confirmed": True}, "unsaid")])
def test_the_picture_of_a_sent_job_is_given_with_who_pressed_and_never_kept(srv, job_apply_home, record, by):
    job = _sent_job(srv, record=record)
    desk, client = _client(srv)
    said = _get(desk, client, f"/api/sent/{job['id']}/picture")
    assert (said.status_code, said.content, said.headers["x-sent-by"]) == (200, _JPEG, by), said.text
    assert said.headers["cache-control"] == "no-store" and said.headers["content-type"] == "image/jpeg"


@pytest.mark.parametrize("key, host, standalone, status", [(False, None, True, 403), (True, "example.com", True, 403),
                                                           (True, None, False, 409)])
def test_the_picture_is_refused_without_the_key_from_another_name_and_inside_claude(srv, job_apply_home, key, host,
                                                                                    standalone, status):
    job = _sent_job(srv)
    desk, client = _client(srv, standalone)
    said = _get(desk, client, f"/api/sent/{job['id']}/picture", key=key, host=host)
    assert said.status_code == status and _JPEG not in said.content, said.text
    assert said.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["/api/sent/{id}/picture/../../x", "/api/sent/..%2F{id}/picture",
                                  "/api/sent/{id}%2F..%2F..%2Fprofile.yaml/picture", "/api/sent/-1/picture",
                                  "/api/sent/99999999999999999999/picture", "/api/sent/999/picture"])
def test_no_address_reaches_a_file_by_its_path(srv, job_apply_home, path):
    job = _sent_job(srv)
    desk, client = _client(srv)
    said = _get(desk, client, path.format(id=job["id"]))
    assert said.status_code == 404 and _JPEG not in said.content and b"first_name" not in said.content, said.text


def test_a_path_in_the_query_is_not_read(srv, job_apply_home):
    other = _sent_job(srv, "Other Fab", picture=b"\xff\xd8 another job's \xff\xd9")
    job = _sent_job(srv)
    desk, client = _client(srv)
    path = f"?path={other['folder']}/before-submit.jpg&job={other['id']}"
    said = _get(desk, client, f"/api/sent/{job['id']}/picture{path}")
    assert said.content == _JPEG, said.content


def test_a_job_without_a_picture_says_why_and_gets_no_other_jobs(srv, job_apply_home):
    _sent_job(srv, "Other Fab")
    on_site = _sent_job(srv, "Site Fab", picture=None, record={})
    none_taken = _sent_job(srv, "Blind Fab", picture=None)
    left = _sent_job(srv, "Left Fab", record={"confirmed": False, "state": "left to the person"})
    not_sent = _sent_job(srv, "Waiting Fab", status="ready_to_submit")
    desk, client = _client(srv)
    said = {j["company"]: _get(desk, client, f"/api/sent/{j['id']}/picture")
            for j in (on_site, none_taken, left, not_sent)}
    assert {s.status_code for s in said.values()} == {404}
    assert not any(b"\xff\xd8" in s.content for s in said.values())
    assert said["Site Fab"].json()["error"] == "No picture: this one was sent on the site itself."
    assert said["Left Fab"].json()["error"] == "No picture: this one was sent on the site itself."
    assert said["Blind Fab"].json()["error"].startswith("No picture: the browser couldn't take one")
    assert said["Waiting Fab"].json()["error"] == "No picture: this one isn't recorded as sent."


def test_a_link_out_of_the_jobs_folder_is_not_followed(srv, job_apply_home):
    other = _sent_job(srv, "Other Fab")
    job = _sent_job(srv, picture=None)
    try:
        (Path(job["folder"]) / "before-submit.jpg").symlink_to(Path(other["folder"]) / "before-submit.jpg")
    except OSError:
        pytest.skip("no links here")
    desk, client = _client(srv)
    said = _get(desk, client, f"/api/sent/{job['id']}/picture")
    assert said.status_code == 404 and _JPEG not in said.content


def test_nothing_of_the_picture_is_in_the_state(srv, job_apply_home):
    _sent_job(srv)
    desk, client = _client(srv)
    state = _get(desk, client, "/api/state").text
    assert "before-submit" not in state and "000-00-0000" not in state and "sent_by" not in state


@pytest.mark.parametrize("asked", [True, False])
def test_a_press_records_who_pressed_and_never_leaves_an_older_picture(srv, job_apply_home, monkeypatch, asked):
    """The record says the person's go-ahead was "you"; a picture an earlier press left is gone where none is taken."""
    job = _sent_job(srv, status="saved", record={})
    review_page(srv, monkeypatch, job["id"])

    async def no_picture(**kw):
        if asked:
            raise RuntimeError("Unable to capture screenshot")
        kw["save_to"].write_bytes(b"new")

    monkeypatch.setattr(srv.browser, "screenshot", no_picture)
    out = run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    assert out["submitted"], out
    folder = Path(job["folder"])
    assert json.loads((folder / "submission.json").read_text(encoding="utf-8"))["sent_by"] == "you"
    picture = folder / "before-submit.jpg"
    assert not picture.exists() if asked else picture.read_bytes() == b"new"


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_applications_row_opens_it_in_the_pages_own_window_and_focus_goes_back(srv, job_apply_home):
    job = _sent_job(srv)
    _sent_job(srv, "Site Fab", picture=None, record={})

    async def go():
        desk = Desk(srv)
        desk.standalone = True
        desk.applier.start = lambda: None
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                asked = []
                page.on("request", lambda r: asked.append(r.url) if "/api/sent/" in r.url else None)
                await page.goto(f"{desk.url}#applications")
                button = page.get_by_role("button", name="See what was sent: Technician at Example Fab")
                await button.wait_for()
                before = list(asked)
                await button.focus()
                await page.keyboard.press("Enter")
                await page.wait_for_selector("#sent[open] #sent-img[src]")
                said = await page.inner_text("#sent-said")
                title = await page.inner_text("#sent-h")
                await page.keyboard.press("Escape")
                await page.wait_for_selector("#sent", state="hidden")
                back = await page.evaluate("() => document.activeElement.getAttribute('aria-label')")
                # (let go of as the window's close is heard, a moment after it is out of sight)
                await page.wait_for_function("() => !document.querySelector('#sent-img').hasAttribute('src')")
                left = await page.get_attribute("#sent-img", "src")
                await page.get_by_role("button", name="See what was sent: Technician at Site Fab").click()
                await page.wait_for_function("() => document.querySelector('#sent-said').textContent"
                                             ".startsWith('No picture')")
                none = (await page.inner_text("#sent-said"), await page.locator("#sent-shot").is_visible())
                await browser.close()
                return before, said, title, back, left, none
        finally:
            await desk.stop()

    before, said, title, back, left, none = run(go())
    assert before == [], "asked only when pressed"
    assert said == "Sent by the desk." and title.startswith("Technician at Example Fab, "), (said, title)
    assert back == "See what was sent: Technician at Example Fab" and left is None, (back, left)
    assert none == ("No picture: this one was sent on the site itself.", False), (none, job)


@pytest.mark.parametrize("had", [b"the page the first press sent", None])
def test_a_press_that_is_not_made_leaves_the_earlier_ones_picture(srv, job_apply_home, monkeypatch, had):
    """The page of a Submit that was held back was never sent, so it is never what "See what was sent" shows."""
    job = _sent_job(srv, status="saved", picture=had, record={"confirmed": False, "sent_by": "desk"})

    async def blocked(*a, **k):
        raise SubmitBlocked("not pressed")

    async def shot(full_page=True, save_to=None):
        save_to.write_bytes(b"a page never sent")
    review_page(srv, monkeypatch, job["id"], press_submit=blocked)
    monkeypatch.setattr(srv.browser, "screenshot", shot)
    out = run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    picture = Path(job["folder"]) / "before-submit.jpg"
    assert out["submitted"] is False and (picture.read_bytes() if picture.exists() else None) == had, out

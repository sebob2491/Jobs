"""A step with a dark layer and a spinner over it, every box filled: the card said "Next is greyed out, so the site
still wants something". A loading layer is waited for, and one that stays is said as a page still loading or hung."""

import pytest

from conftest import fixture_url, run
from test_look_over import quick, state, until  # noqa: F401 (a fixture)

from job_apply import pipeline
from job_apply.pipeline import Applier

pytestmark = pytest.mark.usefixtures("quick")


def stopped(srv, query, monkeypatch, layer_wait):
    monkeypatch.setattr(pipeline, "LOADING_LAYER_WAIT", layer_wait)
    monkeypatch.setattr(pipeline, "STEP_LOAD_WAIT", 2)
    job = srv.add_job(url=fixture_url("site/veiled-step.html") + f"?{query}", title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, int(await r.page.evaluate("localStorage.getItem('next') || 0"))
        finally:
            await applier.stop()

    return run(go())


def test_a_loading_layer_is_waited_for_and_the_step_goes_on(srv, monkeypatch):
    r, pressed = stopped(srv, "lifts", monkeypatch, 30)
    assert (r.code, pressed) != ("button_greyed", 0) and pressed == 1, (r.reason, r.log)
    assert "greyed out" not in r.reason, r.reason


@pytest.mark.parametrize("query", ["stays", "saving"])
def test_a_loading_layer_that_stays_is_said_as_a_page_still_loading(srv, monkeypatch, query):
    r, pressed = stopped(srv, query, monkeypatch, 3)
    assert (r.status, r.code, pressed) == ("needs_you", "page_not_loaded", 0), (r.reason, r.log)
    assert "still loading, or has hung" in r.reason and "Reload it" in r.reason, r.reason
    assert "wants something" not in r.reason, r.reason


def test_a_spinner_in_a_corner_is_no_loading_layer(srv, monkeypatch):
    r, _ = stopped(srv, "side", monkeypatch, 3)
    assert r.code == "button_greyed", (r.reason, r.log)

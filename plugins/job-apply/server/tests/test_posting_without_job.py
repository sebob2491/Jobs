"""A posting drawn without its job, only the site's menu, banner and footer: the card said to press the page's Next or
Continue button. Reloaded once, then said for what it is."""

import pytest

from conftest import fixture_url, run
from test_look_over import quick, state, until  # noqa: F401 (a fixture)

from job_apply.pipeline import Applier

pytestmark = pytest.mark.usefixtures("quick")


@pytest.mark.parametrize("query", ["", "?news"])
def test_a_posting_drawn_without_its_job_is_said_so_after_one_reload(srv, query):
    job = srv.add_job(url=fixture_url("site/posting-without-job.html") + query, title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert (r.status, r.code) == ("needs_you", "posting_closed"), (r.reason, r.log)
    assert "came up without the job, even after I reloaded it" in r.reason and "may have closed" in r.reason, r.reason
    assert "Next or Continue" not in r.reason, r.reason
    assert sum("so I reloaded it" in line for line in r.log) == 1, r.log


@pytest.mark.parametrize("query", ["described", "welcome", "region"])
def test_a_page_with_words_a_greeting_or_a_window_is_not_said_to_be_closed(srv, query):
    job = srv.add_job(url=fixture_url("site/nearly-empty.html") + f"?{query}", title="Technician",
                      company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert "came up without the job" not in r.reason, (r.reason, r.log)

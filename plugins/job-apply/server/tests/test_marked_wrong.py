"""A card said two boxes were marked wrong and asked neither: a filled box the page marks wrong is asked on it. And a
required Gender list showing "Not Specified", still marked invalid, has nothing chosen."""

from conftest import fixture_url, run
from test_look_over import quick, state, until  # noqa: F401 (a fixture)

from job_apply.autofill import unset_choice
from job_apply.pipeline import Applier, _wrong_filled


def test_a_required_not_specified_marked_invalid_is_nothing_chosen():
    gender = {"kind": "combobox", "label": "Gender", "value": "Not Specified", "required": True, "invalid": True}
    assert unset_choice(gender)
    assert not unset_choice({**gender, "invalid": False})  # (a decline the page takes is an answer)


def test_only_a_box_the_person_may_answer_is_asked():
    box = {"id": "1", "kind": "text", "label": "Home Phone", "value": "5550", "invalid": True}
    assert [q["id"] for q in _wrong_filled({"fields": [box]}, set())] == ["1"]
    for other in ({**box, "invalid": False}, {**box, "kind": "password"}, {**box, "label": "Social Security Number"}):
        assert _wrong_filled({"fields": [other]}, set()) == [], other
    assert _wrong_filled({"fields": [box]}, {"1"}) == []


def test_the_card_asks_a_filled_box_the_page_marks_wrong(srv, quick):  # noqa: F811
    job = srv.add_job(url=fixture_url("site/marked-wrong.html"), title="Technician", company="Example Market")["job"]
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
    assert "Home Phone" in [q["label"].rstrip(" *") for q in r.questions], (r.code, r.reason, r.questions)

"""The person's apartment or unit: apart from the street in their profile and their window, in the form's own
box for it, and never lost from an address that goes out. Every address here is made up."""

import copy

import pytest
import yaml
from test_setup_first_run import _next, _open_by_hand, _own_profile
from test_setup_kept import _closed, _go

from conftest import browser_available, run
from job_apply import config, profile_setup, review_check
from job_apply.autofill import plan_autofill, resolve_field
from job_apply.config import Profile

needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser")
STREET, UNIT, WHOLE = "100 Example Blvd.", "Apt. 12", "100 Example Blvd. Apt. 12"


def _profile(line1=WHOLE, line2=None) -> Profile:
    data = copy.deepcopy(Profile.load().data)
    data["personal"]["address"] |= {"line1": line1, "line2": line2}
    return Profile(data)


def _box(fid, label, value="", **more):
    return {"id": fid, "kind": "text", "label": label, "value": value, **more}


def _filled(fields, prof, **more):
    return {f["id"]: f["value"] for f in plan_autofill(fields, prof, {}, **more)["to_fill"]}


@pytest.mark.parametrize("line, apart", [
    (WHOLE, (STREET, UNIT)),
    ("100 Example Blvd, Apt 12", ("100 Example Blvd", "Apt 12")),
    ("100 Example St Apartment 4B", ("100 Example St", "Apartment 4B")),
    ("100 Example St #12", ("100 Example St", "#12")),
    ("100 Example Rd #5", ("100 Example Rd", "#5")),
    ("100 Example St, Unit B", ("100 Example St", "Unit B")),
    ("100 Example St Ste. 200", ("100 Example St", "Ste. 200")),
    ("100 Example St Suite 200", ("100 Example St", "Suite 200")),
    ("100 Example St Apt. # 12", ("100 Example St", "Apt. # 12")),
    ("100 N 5th St Apt12", ("100 N 5th St", "Apt12")),
    *((x, (x, "")) for x in (
        "100 Unit Rd", "5 Apartment Way", "PO Box 12 # 4", "P.O. Box 12 Unit 3", "Highway 12 # Lot", "100 Highway # 12",
        "100 Unit 5", "100 Example St Lot # 5", "100 Example St", "100 Suite Ave", "100 County Rd # 5", "")),
])
def test_a_unit_is_taken_off_the_street_only_where_it_surely_is_one(line, apart):
    assert config.split_address(line) == apart
    assert config.split_address(*apart) == apart  # (and the two stay as they are)


def test_a_unit_given_twice_or_another_one():
    assert config.split_address(WHOLE, "apt 12") == (STREET, "apt 12")
    assert config.split_address(WHOLE, "Building C") == (WHOLE, "Building C")


@pytest.mark.parametrize("lines", [(WHOLE, None), (STREET, UNIT)])
def test_a_form_with_a_second_line_gets_the_two_apart_and_one_without_it_the_whole(job_apply_home, lines):
    prof = _profile(*lines)
    assert _filled([_box("a", "Address Line 1"), _box("b", "Address Line 2")], prof) == {"a": STREET, "b": UNIT}
    assert _filled([_box("a", "Street Address"), _box("b", "Apt, suite, etc. (optional)")], prof) == {
        "a": STREET, "b": UNIT}
    assert _filled([_box("a", "Street Address"), _box("c", "City")], prof)["a"] == WHOLE
    assert _filled([_box("a", "Street Address, Apt/Suite")], prof) == {"a": WHOLE}
    # (a second line that can't be typed in takes nothing)
    assert _filled([_box("a", "Address Line 1"), _box("b", "Address Line 2", disabled=True)], prof) == {"a": WHOLE}


def test_the_unit_goes_in_its_box_after_a_suggestion_put_the_street_alone(job_apply_home):
    shown = [_box("a", "Address Line 1", "100 EXAMPLE BLVD", kind="combobox"), _box("b", "Address Line 2")]
    assert _filled(shown, _profile()) == {"b": UNIT}
    assert _filled(shown, _profile(), refresh=True) == {"b": UNIT}


def test_a_street_box_that_shows_both_leaves_the_second_line_empty(job_apply_home):
    shown = [_box("a", "Address Line 1", "100 Example Blvd Apt 12"), _box("b", "Address Line 2")]
    assert _filled(shown, _profile(), refresh=True) == {}
    assert _filled(shown, _profile(), overwrite=True) == {"a": STREET, "b": UNIT}


def test_only_the_persons_own_home_gets_it(job_apply_home):
    for section in ("Emergency Contact", "Reference 1", "Work Experience 1", "Spouse"):
        theirs = [_box("x", "Address Line 1", section=section), _box("y", "Address Line 2", section=section)]
        got = _filled([_box("a", "Street Address"), *theirs], _profile())
        assert got == {"a": WHOLE}, section
    for label in ("Microsoft Office Suite", "United States", "Apartment maintenance experience"):
        got = resolve_field(_box("x", label), _profile())
        assert got is None or UNIT not in str(got.value), label


def _looks(fields, prof, mine=None, theirs=()):
    return {fid: look.code for fid, look in review_check.boxes({"fields": fields}, prof, {}, mine=mine or {},
                                                             theirs=theirs)}


def test_the_look_before_a_send_takes_the_address_apart_or_together(job_apply_home):
    for prof in (_profile(), _profile(STREET, UNIT)):
        for first, second in ((STREET, UNIT), ("100 EXAMPLE BLVD", "APT 12"), ("100 Example Blvd Apt 12", ""),
                              ("100 Example Blvd", "#12")):
            assert _looks([_box("a", "Address Line 1", first, required=True),
                           _box("b", "Address Line 2", second)], prof) == {}, (first, second)
        assert _looks([_box("a", "Street Address", "100 Example Blvd #12", required=True)], prof) == {}


def test_a_street_without_its_unit_is_still_the_persons_to_look_at(job_apply_home):
    put = {"a": review_check.Put("100 EXAMPLE BLVD", STREET)}
    for prof in (_profile(), _profile(STREET, UNIT)):
        alone = [_box("a", "Address Line 1", "100 EXAMPLE BLVD", required=True)]
        assert _looks(alone, prof) == {"a": "other_answer"}
        both = [*alone, _box("b", "Address Line 2")]
        assert _looks(both, prof) == _looks(both, prof, put) == {"a": "other_answer"}
        assert _looks(both, prof, put, theirs=("b",)) == {}  # (emptied by their own hand)
        wrong = [alone[0], _box("b", "Address Line 2", "Apt 99")]
        assert _looks(wrong, prof) == {"a": "other_answer", "b": "other_answer"}


def _address():
    return yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))["personal"]["address"]


def _save_address(line1, line2=None):
    data = yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))
    data["personal"]["address"] |= {"line1": line1, "line2": line2}
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")


def test_the_window_shows_a_saved_unit_apart_and_saves_it_so(job_apply_home):
    _save_address(WHOLE)
    form = profile_setup.form_of(Profile.load())["personal"]
    assert (form["line1"], form["line2"]) == (STREET, UNIT)
    writes = dict(profile_setup._personal_writes({"personal": form}, Profile.load(),
                                                 profile_setup.form_of(Profile.load())))
    assert writes == {("personal", "address", "line1"): STREET, ("personal", "address", "line2"): UNIT}


def test_a_resumes_unit_goes_in_its_own_box():
    out = profile_setup.fill_empty({}, {"personal": {"line1": "100 Example Blvd, Apt 12"}, "jobs": [], "schools": []})
    assert out["form"]["personal"] == {"line1": "100 Example Blvd", "line2": "Apt 12"}
    assert out["boxes"] == ["line1", "line2"]


@needs_browser
def test_your_profile_has_a_box_for_the_apartment(job_apply_home, srv):
    _own_profile()
    _save_address(WHOLE)

    async def body(page, d):
        await _go(page, 4)
        seen = [await page.input_value(f"[data-sf={k}]") for k in ("line1", "line2")]
        label = await page.evaluate("document.querySelector('[data-sf=line2]').closest('label').innerText")
        await page.fill("[data-sf=line2]", "Apt. 14")
        await _next(page)
        await _closed(page)
        return seen, label

    seen, label = _open_by_hand(srv, body)
    assert seen == [STREET, UNIT] and "Apartment or unit (optional)" in label
    assert (_address()["line1"], _address()["line2"]) == (STREET, "Apt. 14")


# A street box with address suggestions, as Oracle's: the one picked puts the street alone in it, fills in the town and
# the ZIP code, and empties the second line
SUGGESTS = """<form><label for=s>Address Line 1</label>
<input id=s role=combobox aria-autocomplete=list aria-controls=l aria-expanded=false autocomplete=off>
<ul id=l role=listbox hidden></ul>
<label for=u>Address Line 2</label><input id=u><label for=z>ZIP Code</label><input id=z></form>
<script>
const s = document.getElementById("s"), l = document.getElementById("l"), u = document.getElementById("u");
s.addEventListener("input", () => {
  l.innerHTML = "<li role=option>100 EXAMPLE BLVD, Chandler, AZ, 85225</li>";
  l.hidden = false; s.setAttribute("aria-expanded", "true");
  l.firstChild.addEventListener("mousedown", (e) => e.preventDefault());
  l.firstChild.addEventListener("click", () => { s.value = "100 EXAMPLE BLVD"; u.value = "";
    document.getElementById("z").value = "85225"; l.hidden = true; s.setAttribute("aria-expanded", "false"); });
});
</script>"""


@needs_browser
def test_a_picked_suggestion_keeps_the_unit_in_the_second_line(job_apply_home, srv, tmp_path):
    _save_address(WHOLE)
    page = tmp_path / "address.html"
    page.write_text(SUGGESTS, encoding="utf-8")
    run(srv.browser.goto(page.as_uri()))
    run(srv.autofill())
    shown = {f["label"]: f["value"] for f in run(srv.browser.inspect())["fields"]}
    assert shown["Address Line 1"].upper().startswith("100 EXAMPLE BLVD") and "12" not in shown["Address Line 1"]
    assert shown["Address Line 2"] == UNIT


def test_the_street_alone_is_scrubbed_and_copied_apart(job_apply_home):
    from types import SimpleNamespace

    from job_apply.desk import handoff_details
    from job_apply.fixtures import personal_strings

    assert {STREET, WHOLE} <= set(personal_strings(_profile()))
    went_in = SimpleNamespace(public=lambda: {})
    rows = handoff_details(_profile(), SimpleNamespace(went_in=went_in))["groups"][0]["rows"]
    assert {"label": "Street address", "value": STREET} in rows
    assert {"label": "Apartment or unit", "value": UNIT} in rows


# What a review found

def _paired(prof, *fields, **more):
    return _filled(list(fields), prof, **more)


@pytest.mark.parametrize("remembered", ["N/A", "Apt 99"])
def test_a_remembered_second_line_that_is_not_the_unit_leaves_it_on_the_street(job_apply_home, remembered):
    prof = _profile()
    prof.data["answers"] = [{"match": "address line 2", "answer": remembered}]
    fields = [_box("a", "Address Line 1", required=True), _box("b", "Address Line 2")]
    assert _filled(fields, prof) == {"a": WHOLE, "b": remembered}
    shown = [_box("a", "Address Line 1", STREET, required=True), _box("b", "Address Line 2", remembered)]
    assert _looks(shown, prof).get("a") == "other_answer"


@pytest.mark.parametrize("first, second", [
    (_box("x", "Employer Address"), _box("y", "Suite")),
    (_box("x", "School Address"), _box("y", "Address Line 2")),
    (_box("x", "Previous Street Address"), _box("y", "Address Line 2")),
    (_box("x", "Landlord Address"), _box("y", "Unit Number")),
    (_box("x", "Emergency Contact Address"), _box("y", "Apt")),
    (_box("x", "Address Line 1", section="Previous Address"), _box("y", "Address Line 2", section="Previous Address")),
    (_box("x", "Branch", section="Military Service"), _box("y", "Unit", section="Military Service")),
    (_box("x", "Name", section="Landlord"), _box("y", "Apt", section="Landlord")),
    (_box("x", "Address Line 1", section="Landlord"), _box("y", "Apt", section="Landlord")),
])
@pytest.mark.parametrize("lines", [(WHOLE, None), (STREET, UNIT)])
def test_the_unit_never_goes_into_another_address(job_apply_home, lines, first, second):
    prof = _profile(*lines)
    got = _paired(prof, _box("a", "Street Address"), first, second)
    assert "y" not in got and "12" not in str(got.get("x", "")), got
    assert got["a"] == WHOLE


def test_a_previous_street_shown_without_the_unit_is_not_flagged_for_it(job_apply_home):
    old = _box("x", "Previous Street Address", STREET)
    assert "x" not in _looks([old], _profile())


@pytest.mark.parametrize("between", [
    _box("r", "Is this your mailing address?", kind="radio_group", options=["Yes", "No"]),
    _box("r", "Address Type", kind="select", options=["Home", "Other"]),
    _box("r", "Address Type", kind="combobox", options=["Home", "Other"]),
    _box("r", "Address Type", kind="combobox"),
    _box("r", "My address is outside the United States", kind="checkbox"),
])
def test_a_list_or_a_tick_between_the_lines_does_not_part_them(job_apply_home, between):
    got = _paired(_profile(), _box("a", "Address Line 1"), between, _box("b", "Address Line 2"))
    assert (got["a"], got["b"]) == (STREET, UNIT)


def test_a_unit_box_just_before_the_street(job_apply_home):
    got = _paired(_profile(), _box("b", "Apt/Unit #"), _box("a", "Street Address"))
    assert got == {"a": STREET, "b": UNIT}


@pytest.mark.parametrize("line, unit, apart", [
    ("100 Example Blvd Apt 4", "4", "Apt 4"), ("100 Example Blvd Apt 4", "#4", "Apt 4"),
    ("100 Example Blvd #4", "Apt 4", "Apt 4"), ("100 Example Blvd #4", "4", "#4"),
])
def test_one_unit_written_two_ways_is_not_doubled(line, unit, apart):
    assert config.split_address(line, unit) == ("100 Example Blvd", apart)


@pytest.mark.parametrize("unit, whole", [("12", "100 Example Blvd. #12"), ("4B", "100 Example Blvd. #4B"),
                                         ("#4", "100 Example Blvd. #4")])
def test_a_short_unit_is_scrubbed_where_it_is_the_whole_value(job_apply_home, unit, whole):
    from job_apply.fixtures import personal_strings, redact

    secrets = personal_strings(_profile(STREET, unit))
    assert whole in secrets and f"{STREET} {unit}" in secrets
    assert redact(unit, secrets) == "REDACTED"
    other = f"Shift {unit} starts"
    assert redact(other, secrets) == other


def test_a_street_showing_the_unit_beside_another_one_is_looked_at(job_apply_home):
    shown = [_box("a", "Address Line 1", "100 Example Blvd Apt 12", required=True),
             _box("b", "Address Line 2", "Apt 4")]
    assert _looks(shown, _profile()).get("b") == "other_answer"


def test_a_box_that_says_to_leave_the_unit_out_is_not_flagged(job_apply_home):
    label = "Street Address (do not include apt)"
    assert _filled([_box("a", label)], _profile()) == {"a": STREET}
    assert _looks([_box("a", label, STREET, required=True)], _profile()) == {}


@pytest.mark.parametrize("one, two", [("Street 1", "Street 2"), ("Street Line 1", "Street Line 2"),
                                      ("Street Address 1", "Street Address 2")])
def test_a_second_street_line_is_the_units(job_apply_home, one, two):
    assert _paired(_profile(), _box("a", one), _box("b", two)) == {"a": STREET, "b": UNIT}


# A street box whose list knows the street alone
STREETS = """<form><label for=s>Street Address</label>
<input id=s role=combobox aria-autocomplete=list aria-controls=l aria-expanded=false autocomplete=off>
<ul id=l role=listbox hidden></ul></form>
<script>
const s = document.getElementById("s"), l = document.getElementById("l");
s.addEventListener("input", () => {
  const known = "100 Example Blvd., Chandler, AZ";
  l.innerHTML = known.toLowerCase().startsWith(s.value.toLowerCase()) ? `<li role=option>${known}</li>` : "";
  l.hidden = !l.innerHTML; s.setAttribute("aria-expanded", String(!l.hidden));
  if (l.firstChild) { l.firstChild.addEventListener("mousedown", (e) => e.preventDefault());
    l.firstChild.addEventListener("click", () => { s.value = "100 Example Blvd."; l.hidden = true;
      s.setAttribute("aria-expanded", "false"); }); }
  else { l.innerHTML = "<li role=option>200 Other Rd, Mesa, AZ</li>"; l.hidden = false;
    s.setAttribute("aria-expanded", "true"); }
});
</script>"""


@needs_browser
def test_a_list_that_knows_the_street_alone_gets_it(job_apply_home, srv, tmp_path):
    _save_address(WHOLE)
    page = tmp_path / "streets.html"
    page.write_text(STREETS, encoding="utf-8")
    run(srv.browser.goto(page.as_uri()))
    run(srv.autofill())
    assert run(srv.browser.inspect())["fields"][0]["value"] == STREET


@pytest.mark.parametrize("line", ["100 Example Blvd. Apt. 3033", "100 Example Blvd., Apt. 3033"])
def test_a_full_stop_after_the_street_and_the_unit_splits_and_the_unit_goes_once(job_apply_home, line):
    street, unit = "100 Example Blvd.", "Apt. 3033"
    assert config.split_address(line) == (street, unit)
    for prof in (_profile(line), _profile(line, unit), _profile(line, "3033")):
        assert prof.home_address == (street, unit)
        assert _filled([_box("a", "Street Address")], prof) == {"a": f"{street} {unit}"}
        assert _filled([_box("a", "Address Line 1"), _box("b", "Address Line 2")], prof) == {"a": street, "b": unit}


@pytest.mark.parametrize("theirs", ["Company Name", "Current Employer", "Landlord Name", "Emergency Contact Name",
                                    "Branch of Service", "Employer City", "Phone"])
@pytest.mark.parametrize("unit_box", ["Suite", "Unit Number", "Apt"])
def test_a_box_that_is_no_part_of_an_address_ends_the_pairing(job_apply_home, theirs, unit_box):
    got = _filled([_box("a", "Street Address"), _box("c", "City"), _box("x", theirs), _box("y", unit_box)], _profile())
    assert got["a"] == WHOLE and "y" not in got, got
    before = _filled([_box("x", theirs), _box("y", unit_box), _box("a", "Street Address")], _profile())
    assert before["a"] == WHOLE and "y" not in before, before


def test_the_rest_of_an_address_may_stand_between_the_street_and_the_unit(job_apply_home):
    between = [_box(i, x) for i, x in (("c", "City"), ("s", "State"), ("z", "ZIP Code"), ("k", "Country"),
                                       ("o", "County"))]
    got = _filled([_box("a", "Street Address"), *between, _box("b", "Apartment")], _profile())
    assert (got["a"], got["b"]) == (STREET, UNIT)


@pytest.mark.parametrize("section", ["Previous Applicants: please update your details",
                                     "Military and Personal Information", "Work Experience Coordinator"])
def test_a_sections_other_words_do_not_drop_the_unit(job_apply_home, section):
    assert _filled([_box("a", "Street Address", section=section)], _profile()) == {"a": WHOLE}
    pair = [_box("a", "Street Address", section=section), _box("b", "Address Line 2", section=section)]
    assert _filled(pair, _profile()) == {"a": STREET, "b": UNIT}
    assert _looks([_box("a", "Street Address", STREET, section=section, required=True)], _profile()) \
        == {"a": "other_answer"}


def test_another_homes_section_is_quiet_only_beside_the_persons_own_street(job_apply_home):
    old = _box("x", "Street Address", STREET, section="Previous Address", required=True)
    assert _looks([old], _profile()) == {"x": "other_answer"}
    assert "x" not in _looks([_box("a", "Street Address", WHOLE), old], _profile())
    assert _filled([_box("a", "Street Address", section="Previous Address")], _profile()) == {"a": WHOLE}


@pytest.mark.parametrize("none", ["N/A", "na", "None", "no", "-", "--", "."])
def test_a_second_line_that_says_there_is_none_is_empty(none):
    assert config.split_address(WHOLE, none) == (STREET, UNIT)
    assert config.split_address(STREET, none) == (STREET, "")


def test_one_number_under_two_words_goes_in_once():
    assert config.split_address(WHOLE, "Unit 12") == (STREET, "Unit 12")


def test_a_card_never_shows_or_settles_anothers_suite_with_the_unit(job_apply_home):
    from types import SimpleNamespace

    from job_apply import from_before

    _save_address(WHOLE)
    plan = plan_autofill([_box("a", "Street Address"), _box("x", "Company Name"),
                          _box("y", "Suite", required=True)], Profile.load(), {})
    asked = [q for q in plan["needs_input"] if q["id"] == "y"]
    run = SimpleNamespace(once={}, remembered={}, wont_take={}, questions=asked, company="Acme")
    assert asked and from_before.answers(run, Profile.load(), {}) == {}
    assert from_before.found(run, asked[0], Profile.load(), {}) is None


@needs_browser
def test_a_card_for_a_box_left_empty_carries_the_mark(job_apply_home, srv, tmp_path):
    from job_apply import pipeline

    _save_address(WHOLE)
    page = tmp_path / "p.html"
    page.write_text("<form><label for=s>Street Address</label><input id=s><label for=e>Company Name</label><input id=e>"
                    "<label for=u>Suite *</label><input id=u required></form>", encoding="utf-8")
    run(srv.browser.goto(page.as_uri()))
    data = run(srv.browser.inspect())
    suite = data["fields"][-1]
    desk = pipeline.Applier(srv)
    asked = desk._boxes_asked(pipeline.Run(job_id=1), data, [{"id": suite["id"], "label": suite["label"]}])
    assert asked[0].get("not_own_unit") is True


@pytest.mark.parametrize("between", [
    [{"kind": "select", "label": "Military Branch", "options": ["Army", "Navy"]}],
    [{"kind": "radio_group", "label": "Have you worked for us before?", "options": ["Yes", "No"]},
     {"kind": "select", "label": "Department", "options": ["ICU", "ER"]}],
    [{"kind": "number", "label": "Desired Pay"}],
])
def test_any_box_that_is_no_part_of_an_address_ends_the_pairing(job_apply_home, between):
    middle = [_box(f"m{i}", b["label"], **{k: v for k, v in b.items() if k != "label"}) for i, b in enumerate(between)]
    got = _filled([_box("a", "Street Address"), _box("z", "Zip Code"), *middle, _box("u", "Unit", required=True)],
                  _profile())
    assert got["a"] == WHOLE and "u" not in got


@pytest.mark.parametrize("label", ["Address 2 (County)", "Address Line 2 - County", "Address Line 2: City, State, Zip"])
def test_a_second_line_that_asks_another_part_of_the_address_is_asked(job_apply_home, label):
    assert _filled([_box("a", "Street Address"), _box("b", label)], _profile()).get("b") != UNIT


def test_a_unit_the_form_shows_in_a_box_of_its_own_makes_no_card(job_apply_home):
    fields = [_box("a", "Street Address", STREET), _box("c", "Cross Street", "Main"), _box("p", "Phone", "1"),
              _box("b", "Apartment", UNIT)]
    assert "a" not in _looks(fields, _profile())


def test_a_remembered_street_still_leaves_the_unit_its_box(job_apply_home):
    data = copy.deepcopy(_profile().data)
    data["answers"] = [*(data.get("answers") or []), {"match": "street address", "answer": STREET}]
    fields = [_box("a", "Street Address"), _box("b", "Apt, suite, etc. (optional)")]
    assert _filled(fields, Profile(data)) == {"a": STREET, "b": UNIT}


@pytest.mark.parametrize("label", ["Address Line Two", "Address cont.", "Address (continued)"])
def test_a_second_line_in_other_words_is_the_units(job_apply_home, label):
    assert _filled([_box("a", "Street Address"), _box("b", label)], _profile()) == {"a": STREET, "b": UNIT}

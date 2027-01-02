"""An answer given once, put into each site's own list in that site's words (made-up employers)."""
import pytest
from conftest import FIXTURES, fixture_url, run
from job_apply import config
from job_apply.autofill import _own_website, answer_to_remember, is_own_site, resolve_field
from test_phenom_rows import Desk, site, until_stopped  # noqa: F401
from test_phenom_rows import review as review_page

JOB = {"company": "Example Market"}
LISTS = {
    "A": ("Select One|Arizona State University|Career Builder|Educational Facility|I am a Former Employee|"
          "Job Fair/Career Day|Other|Referred by Employee at Example Market|State/Local Job Service|Youtube", None),
    "B": ("Job Board|Jobcase|Job Fair|Other Social Network|Other Website|Referral|Example Market Careers|"
          "Road Dog Trucking|School or University|Word of Mouth|YouTube", "Example Market Careers"),
    "C": ("Select One|Association Career Site|ExampleMarket.com|Conference|National Healthcare Career Network|"
          "Referred by Example Market or Sample Health employee|SampleHealth.com|ZipRecruiter.com",
          "ExampleMarket.com"),
    "C2": ("Association Career Site|SampleHealth.com|Sample Health Career Site|Conference", None),
    "D": ("Charity Referral|I love your stores!|Job Board|Other|Recruiter Contacted Me|Social Media|Word of mouth",
          None),
    "E": ("Career Websites|Direct Source", None),
    "F": ("Corporate Website|Digital Advertising|Email/Text|Events|Job Boards|Personal Connection|Signage",
          "Corporate Website"),
    "F2": ("ExampleMarket.com/careers", "ExampleMarket.com/careers"),
    "G": ("Employee Referral|External Referral|Job Board|Job Fair|Other|Social Network|Walk-In", None),
    "I": ("Please Select|Career Fair / Event|Company Career Site|Job Board|Other|Referred|Social Media",
          "Company Career Site"),
    "J": ("Example Market Sources|Recruiter Sourced|Employee Referral|Job Boards", None),
    "K": ("Please Select|Example Market Career Site|Indeed|LinkedIn|Store Hiring Event|ShipCenter Hiring Event|"
          "College Hiring Event|Example Market Recruiter|Recruitement Agency|Other", "Example Market Career Site"),
    "L": ("Please Select|Billboard/Outdoor Ad|College or University Event|Employee Referral|Glassdoor|Indeed|LinkedIn|"
          "LinkedIn corporate page|Online Ad (banner/display)|Recruiter Contacted Me|Twitter|ZipRecruiter|"
          "Corporate Website", "Corporate Website"),
    "two": ("Example Market Careers|Example Market.com|Job Board", None),
}


@pytest.mark.parametrize("which", LISTS)
def test_company_website_in_each_sites_words(which):
    options, want = LISTS[which]
    assert _own_website("Company website", options.split("|"), JOB) == want


def _person(home, answer="Company Website"):
    profile = home / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("how_did_you_hear: LinkedIn",
                                                                   f"how_did_you_hear: {answer}"), encoding="utf-8")


def _person_is(home, was, now):
    profile = home / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace(f"how_did_you_hear: {was}",
                                                                   f"how_did_you_hear: {now}"), encoding="utf-8")


def _fill(srv, page, company="Example Market"):
    name, _, query = page.partition("?")
    job = srv.add_job(url=fixture_url(name) + "?" + query, title="Clerk", company=company)["job"]
    run(srv.open_application(job["id"]))
    result = run(srv.autofill(job_id=job["id"]))
    shown = run(srv.browser.inspect())["fields"]
    return result, [f.get("value") for f in shown]


@pytest.mark.parametrize("which", ["B", "C", "I", "K"])
def test_a_listbox_takes_the_employers_own_site(srv, job_apply_home, which):
    _person(job_apply_home)
    options, want = LISTS[which]
    result, shown = _fill(srv, "site_words_listbox.html?o=" + options.replace("&", "and"))
    assert shown[0] == want, (shown, result)


def test_a_group_named_corporate_website_takes_the_employers_site_inside_it(srv, job_apply_home):
    _person(job_apply_home)
    result, shown = _fill(srv, "workday_prompt_2026.html?groups=site")
    assert "ExampleMarket.com/careers" in str(shown[0]), (shown, result)


def test_a_saved_corporate_website_picks_the_one_entry_of_its_group(srv, job_apply_home):
    _person(job_apply_home, "Corporate Website")
    result, shown = _fill(srv, "workday_prompt_2026.html?groups=site")
    assert "ExampleMarket.com/careers" in str(shown[0]), (shown, result)


HEARD = "How Did You Hear About Us?*"


def _learn(picked, company="Example Market", label=HEARD):
    config.save_answer(label, answer_to_remember(label, picked, company), company)


@pytest.mark.parametrize("picked, kept", [
    ("Example Market Careers", "[employer] Careers"),
    ("ExampleMarket.com/careers", "[employer].com/careers"),
    ("Example Market.com/careers", "[employer].com/careers"),
    ("Referred by Employee at Example Market", None),
])
def test_the_employers_name_in_a_pick_stands_for_any_employers(picked, kept):
    assert answer_to_remember(HEARD, picked, "Example Market") == kept


def test_the_general_answer_comes_before_what_was_picked_elsewhere(job_apply_home):
    _person(job_apply_home, "Job Board")
    _learn("LinkedIn")
    box = {"id": "1", "kind": "select", "label": HEARD, "options": ["LinkedIn", "Job Board"]}
    assert resolve_field(box, config.Profile.load(), JOB).value == "Job Board"


def test_a_pick_is_tried_on_the_next_list_in_that_employers_words(srv, job_apply_home):
    _person(job_apply_home)
    _learn("Example Market Careers")
    result, shown = _fill(srv, "site_words_listbox.html?o=Word of Mouth|Sample Foods Careers|Other", "Sample Foods")
    assert shown[0] == "Sample Foods Careers", (shown, result)
    _person_is(job_apply_home, "Company Website", "Job board")
    assert _resolved("Sample Foods", ["Word of Mouth", "Sample Foods Careers", "Other"]) is None


def test_a_pick_another_question_kept_is_tried_by_its_exact_words(srv, job_apply_home):
    _person(job_apply_home)
    _learn("Our Podcast", label="Where did you hear about this position?")
    result, shown = _fill(srv, "site_words_listbox.html?o=Our Podcasts|Our Podcast|Other")
    assert shown[0] == "Our Podcast", (shown, result)


def test_other_is_not_picked_for_them(srv, job_apply_home):
    _person(job_apply_home)
    result, shown = _fill(srv, "site_words_listbox.html?o=Word of Mouth|Other")
    assert shown[0] == "Select One" and result["needs_input"], (shown, result)


def test_a_pick_inside_a_group_goes_in_on_the_next_job_after_a_restart(srv, job_apply_home):
    profile = job_apply_home / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("how_did_you_hear: LinkedIn",
                                                                   "how_did_you_hear: ''"), encoding="utf-8")
    page = "workday_prompt_2026.html?groups=site&topsearch"
    _fill(srv, page)
    box = run(srv.browser.inspect())["fields"][0]["id"]
    assert not run(srv.browser.fill([{"id": box, "value": "Corporate Website"}]))[0]["ok"]  # its entries, on a card
    _learn("ExampleMarket.com/careers")
    srv.browser._groups.clear()
    srv.browser._groups_read = False
    job = srv.add_job(url=fixture_url("workday_prompt_2026.html") + "?groups=site&topsearch&2", title="Cashier",
                      company="Example Market")["job"]
    run(srv.open_application(job["id"]))
    result = run(srv.autofill(job_id=job["id"]))
    shown = run(srv.browser.inspect())["fields"][0].get("value")
    assert "ExampleMarket.com/careers" in str(shown), (shown, result)


def test_a_cards_how_heard_pick_still_goes_into_its_own_application(job_apply_home):
    from job_apply.autofill import keeps_the_pick

    _person(job_apply_home, "Job board")
    prof = config.Profile.load()
    assert keeps_the_pick(prof, HEARD, {"kind": "combobox"})
    assert not keeps_the_pick(prof, "Desired shift", {"kind": "select"})


def test_a_list_with_no_such_choice_is_said_in_words_with_the_whole_list(srv, job_apply_home):
    from job_apply.pipeline import Run

    _person(job_apply_home)
    options = "|".join(f"Source {n}" for n in range(40))
    run(srv.browser.goto(fixture_url("site_words_listbox.html") + "?o=" + options))
    box = run(srv.browser.inspect())["fields"][0]["id"]
    failed = run(srv.browser.fill([{"id": box, "value": "Company website"}]))[0]
    assert failed["options"] == options.split("|")
    run_ = Run(job_id=1)
    run_.questions = [{"label": HEARD, "error": failed["error"], "options": failed["options"]}]
    shown = run_.public()["questions"][0]["error"]
    assert shown == "the site's list has no such choice: pick one from the list"


@pytest.mark.parametrize("error", [
    "ValueError: 'Company website' doesn't match any option: ['A', 'B']",
    "NoMatch: 'Company website' doesn't match any suggestion: ['A']",
    "PickedAGroup: 'Corporate Website' is a group; pick one of its entries: ['x']",
    "ValueError: nothing in its list matched 'x'",
])
def test_no_error_name_or_code_list_reaches_the_card(error):
    from job_apply.pipeline import Run

    run_ = Run(job_id=1)
    run_.questions = [{"label": HEARD, "error": error}]
    shown = run_.public()["questions"][0]["error"]
    assert not any(word in shown for word in ("Error", "Match", "Group", "[", "'x'")), shown


def test_a_list_labelled_source_takes_the_corporate_website(job_apply_home):
    _person(job_apply_home)
    options, want = LISTS["L"]
    box = {"id": "1", "kind": "select", "label": "Source", "options": options.split("|")}
    assert resolve_field(box, config.Profile.load(), JOB).value == want


SHIFTS = ["Early Morning", "Day", "Evening", "Overnight", "Weekend"]


@pytest.mark.parametrize("answer, options, ticked", [
    ("Any shift", SHIFTS, SHIFTS),
    ("Days", SHIFTS, None),
    ("Any shift", [*SHIFTS, "Not available"], None),
])
def test_any_shift_ticks_every_shift(job_apply_home, answer, options, ticked):
    config.save_bank_answer("shift", answer)
    config.save_bank_answer("weekends", "Yes")
    box = {"id": "1", "kind": "checkbox_group", "label": "Shift Availability (check all that apply)",
           "options": options, "required": True}
    ans = resolve_field(box, config.Profile.load(), JOB)
    got = ans.value if ans is not None else None
    assert (got == ticked) if ticked else not isinstance(got, list), got


def test_one_employers_pick_never_stands_before_the_general_answer_elsewhere(srv, job_apply_home):
    _person(job_apply_home)
    _learn("I love your stores!", "Sample Foods", "How Did You Hear About Us")
    result, shown = _fill(srv, "site_words_listbox.html?o=Job Board|Example Market Careers|Word of Mouth")
    assert shown[0] == "Example Market Careers", (shown, result)


def _resolved(company, options):
    box = {"id": "1", "kind": "select", "label": HEARD, "options": options}
    ans = resolve_field(box, config.Profile.load(), {"company": company})
    return ans.value if ans is not None else None


def test_each_employers_pick_is_kept_beside_the_newer_ones(job_apply_home):
    _person(job_apply_home)
    _learn("I love your stores!", "Sample Foods")
    _learn("Careers Site", "Third Fab")
    assert _resolved("Sample Foods", ["I love your stores!", "Job Board"]) == "I love your stores!"
    assert _resolved("Example Market", ["Careers Site", "Job Board"]) == "Careers Site"


def test_a_pick_of_another_source_is_that_employers_alone(job_apply_home):
    _person(job_apply_home)
    _learn("Indeed", "Sample Foods")
    assert _resolved("Example Market", ["Indeed", "Word of Mouth"]) is None
    assert _resolved("Sample Foods", ["Indeed", "Word of Mouth"]) == "Indeed"


@pytest.mark.parametrize("option", ["Association Career Site", "Sample Health Career Site"])
def test_a_general_company_website_is_never_anothers_careers_site(option):
    from job_apply.browser import _general_heard_entry, _general_heard_group

    field = {"employer": "Example Market"}
    assert _general_heard_group("Company website", [option, "Conference"], field) is None
    assert _general_heard_entry("Company website", [option, "Conference"], field=field) is None


def test_old_picks_that_name_no_employer_never_go_ahead_of_the_profiles_answer(job_apply_home):
    """Kept before picks were marked with their employer: one for each wording of the question."""
    _person(job_apply_home)
    old = {"How Did You Hear About Us?": "Career Websites", "How did you hear about this job?": "LinkedIn",
           "How did you hear about this position?": "Job Board", "Where did you hear about us?": "Indeed",
           "How did you hear about this opportunity?": "Company Website"}
    for label, answer in old.items():
        config.save_answer(label, answer)
    before = config.answers_path().read_text(encoding="utf-8")
    boards = ["LinkedIn", "Job Board", "Indeed", "Word of Mouth"]
    for label in old:
        box = {"id": "1", "kind": "select", "label": label, "options": [*boards, "Example Market Careers"]}
        assert resolve_field(box, config.Profile.load(), JOB).value == "Example Market Careers", label
        assert resolve_field({**box, "options": boards}, config.Profile.load(), JOB) is None, label
    assert config.answers_path().read_text(encoding="utf-8") == before


@pytest.mark.parametrize("option", ["Market Basket Career Site", "Cleveland Clinic Career Site", "Employee Website",
                                    "Facebook Page Website", "Job Search Site", "Website / Job Board Posting"])
@pytest.mark.parametrize("company", ["Example Market", "Mayo Clinic"])
def test_another_names_site_is_not_the_employers(option, company):
    assert _own_website("Company website", [option, "Conference"], {"company": company}) is None


@pytest.mark.parametrize("pick", ["Word of Mouth", "Jane Doe", "The Example Podcast", "I love your stores!"])
def test_only_the_same_kind_of_source_goes_to_another_employer(job_apply_home, pick):
    _person(job_apply_home)
    _learn(pick, "Sample Foods")
    config.save_answer("Where did you hear about us?", pick)  # (an old unmarked one)
    for label in (HEARD, "Where did you hear about us?"):
        box = {"id": "1", "kind": "select", "label": label, "options": [pick, "Conference"]}
        assert resolve_field(box, config.Profile.load(), JOB) is None, label
    assert _resolved("Sample Foods", [pick, "Conference"]) == pick


@pytest.mark.parametrize("general", ["LinkedIn", "''"])
def test_a_linkedin_pick_goes_elsewhere_only_when_the_general_answer_is_linkedin(job_apply_home, general):
    _person(job_apply_home, general)
    _learn("LinkedIn.com", "Sample Foods")
    want = "LinkedIn.com" if general == "LinkedIn" else None
    assert _resolved("Example Market", ["LinkedIn.com", "Word of Mouth"]) == want


def test_a_pick_is_translated_only_where_the_general_answer_is_the_companys_site(job_apply_home):
    from job_apply.autofill import picked_before

    assert picked_before(["[x] Careers"], ["Example Market Careers"], JOB, "Job board") is None
    assert picked_before(["Careers Site"], ["Example Market Careers"], JOB, "Job board") is None
    assert picked_before(["Careers Site"], ["Example Market Careers"], JOB, "Company website")
    assert picked_before(["Our Podcast Page"], ["Example Market Careers"], JOB, "Company website") is None


def test_a_general_answer_given_as_the_common_question_takes_the_sites_words(job_apply_home):
    _person(job_apply_home, "''")
    config.save_bank_answer("heard_about", "Company website")
    assert _resolved("Example Market", ["Job Board", "Example Market.com"]) == "Example Market.com"


FIVE_BOX = {"id": "1", "kind": "checkbox_group", "label": "Shift Availability (check all that apply)",
            "options": SHIFTS, "required": True}


def _shifts(job_apply_home, banks, **over):
    config.save_bank_answer("shift", "Any shift")
    for bank, answer in banks.items():
        config.save_bank_answer(bank, answer)
    ans = resolve_field({**FIVE_BOX, **over}, config.Profile.load(), JOB)
    return ans.value if ans is not None else None


@pytest.mark.parametrize("banks", [{}, {"weekends": "No"}, {"weekends": "Yes", "open_availability": "No"}])
def test_any_shift_never_ticks_a_weekend_the_person_did_not_say_yes_to(job_apply_home, banks):
    assert _shifts(job_apply_home, banks) is None


@pytest.mark.parametrize("over", [
    {"label": "Shift Availability (select one)"}, {"label": "Shift preference: choose only one"},
    {"options": ["Day (requires a license)", "Evening"]},
])
def test_any_shift_asks_where_one_is_wanted_or_a_choice_says_more(job_apply_home, over):
    assert _shifts(job_apply_home, {"weekends": "Yes"}, **over) is None


def test_any_shift_takes_hours_and_days_in_brackets(job_apply_home):
    options = ["Day (7am - 3pm)", "Weekend (Sat & Sun)"]
    assert _shifts(job_apply_home, {"weekends": "Yes"}, options=options) == options


def test_an_unmarked_answer_is_kept_beside_a_newer_pick_and_none_is_dropped(job_apply_home):
    config.save_answer(HEARD, "Word of Mouth")
    for n in range(55):
        _learn(f"Source {n}", f"Employer {n}")
    entry = config.Profile.load().get("answers")[0]
    assert {"answer": "Word of Mouth"} in entry["earlier"] and len(entry["earlier"]) == 55


def _picks():
    return [r for r in config.remembered_answers() if "picked" in r]


def test_each_kept_pick_is_listed_with_its_employer_and_its_own_change_and_forget(job_apply_home):
    _learn("I love your stores!", "Sample Foods")
    _learn("Example Market Careers")
    rows = _picks()
    assert [(r["picked"], r["answer"]) for r in rows] == [
        ("Example Market", "(the employer's name) Careers"), ("Sample Foods", "I love your stores!")]
    config.change_answer(rows[1]["id"], "Job Fair")
    assert [r["answer"] for r in _picks()][1] == "Job Fair"
    config.change_answer(rows[0]["id"], "(the employer's name) Website")
    assert config.Profile.load().get("answers")[0]["answer"] == "[employer] Website"
    config.forget_answer(_picks()[0]["id"])
    assert [(r["picked"], r["answer"]) for r in _picks()] == [("Sample Foods", "Job Fair")]
    _learn("Conference", "Third Fab")
    config.forget_answer(_picks()[1]["id"])
    assert [r["answer"] for r in _picks()] == ["Conference"]


def test_a_group_whose_entries_draw_late_is_named_with_its_entries(srv, job_apply_home):
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html") + "?groups=site&slowgroup"))
    box = run(srv.browser.inspect())["fields"][0]["id"]
    failed = run(srv.browser.fill([{"id": box, "value": "Corporate Website"}]))[0]
    assert failed.get("group") == "Corporate Website" and failed["options"] == ["ExampleMarket.com/careers"], failed


def test_a_groups_name_is_not_kept_as_an_answer(job_apply_home):
    _learn("I love your stores!", "Sample Foods")
    _learn("Career Websites")
    config.forget_group_pick(HEARD, "Career Websites", "Third Fab")
    assert [r["answer"] for r in _picks()] == ["Career Websites", "I love your stores!"]
    config.forget_group_pick(HEARD, "Career Websites", "Example Market")
    assert [r["answer"] for r in _picks()] == ["I love your stores!"]


def test_a_job_board_kept_from_another_employer_never_beats_the_companys_site(job_apply_home):
    _person(job_apply_home)
    _learn("Job Board", "Sample Foods")
    assert _resolved("Example Market", ["Job Board", "Company Career Site"]) == "Company Career Site"


def test_a_group_that_does_not_open_is_opened_afresh_once(srv, job_apply_home):
    page = fixture_url("workday_prompt_2026.html") + "?groups=site&topsearch"
    run(srv.browser.goto(page))
    box = run(srv.browser.inspect())["fields"][0]["id"]
    assert run(srv.browser.fill([{"id": box, "value": "Corporate Website"}]))[0]["options"]  # (its entries, learned)
    run(srv.browser.goto(page + "&shy"))
    box = run(srv.browser.inspect())["fields"][0]["id"]
    got = run(srv.browser.fill([{"id": box, "value": "ExampleMarket.com/careers"}]))[0]
    assert got["ok"], got


def test_no_saved_answer_is_tried_in_a_box_answered_on_this_jobs_card(srv, job_apply_home):
    from job_apply.autofill import norm
    from job_apply.pipeline import once_key

    _person(job_apply_home)
    job = srv.add_job(url=fixture_url("site_words_listbox.html") + "?o=Company Career Site|Job Board", title="Clerk",
                      company="Example Market")["job"]
    run(srv.open_application(job["id"]))
    field = run(srv.browser.inspect())["fields"][0]
    key = once_key({norm(field["label"])}, field)
    token = srv.CARD_KEYS.set({key: None})
    result = run(srv.autofill(job_id=job["id"]))
    srv.CARD_KEYS.reset(token)
    assert run(srv.browser.inspect())["fields"][0].get("value") == "Select One", result


def _kept(*entries):
    import yaml

    config.answers_path().write_text(yaml.safe_dump({"answers": list(entries)}), encoding="utf-8")


def _card(answer, question, company="", **extra):
    return {"match": config.question_pattern(question), "answer": answer, "question": question,
            **({"from": company} if company else {}), **extra}


@pytest.mark.parametrize("worded", [True, False])
def test_with_no_general_answer_nothing_kept_elsewhere_or_unmarked_goes_in(job_apply_home, worded):
    _person(job_apply_home, "~")
    entries = [_card("Career Websites", "How did you hear about this job?", "Sample Foods"),
               _card("LinkedIn", "How did you hear about this position?", "Third Fab"),
               _card("Job Board", "How Did You Hear About Us?")]
    if not worded:  # (kept under a wording alone)
        entries = [{k: v for k, v in e.items() if k != "question"} for e in entries]
    _kept(*entries)
    options = ["Career Websites", "LinkedIn", "Job Board", "Company Career Site"]
    for e in ["How did you hear about this job?", "How did you hear about this position?",
              "How Did You Hear About Us?"]:
        box = {"id": "1", "kind": "select", "label": e, "options": options}
        assert resolve_field(box, config.Profile.load(), JOB) is None, e


@pytest.mark.parametrize("marked", [True, False])
@pytest.mark.parametrize("choice, options, want", [
    ("Company website", ["Job Board", "Corporate Website"], "Corporate Website"),
    ("Company website", ["Job Board", "Company Career Site"], "Company Career Site"),
    ("Job board", ["Job Board", "Company Career Site"], "Job Board"),
])
def test_the_common_questions_answer_goes_in_everywhere(job_apply_home, marked, choice, options, want):
    _person(job_apply_home, "~")
    config.save_bank_answer("heard_about", choice)
    if not marked:  # (an old file: an exact choice under the common question's own pattern)
        match = next(q["match"] for q in config.question_bank() if q["id"] == "heard_about")
        _kept({"match": match, "answer": choice}, _card("LinkedIn", HEARD, "Third Fab"))
    assert _resolved("Example Market", options) == want


def _hear(srv, value, query):
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html") + "?" + query))
    box = run(srv.browser.inspect())["fields"][0]["id"]
    got = run(srv.browser.fill([{"id": box, "value": value}]))[0]
    return got, run(srv.browser.inspect())["fields"][0]


@pytest.mark.parametrize("query", ["groups=site&plain=Job Search Website", "groups=site&plain=Job Board Website",
                                   "groups=staffing&plain=Website / Job Board Posting",
                                   "groups=site&plain=Job Search Website&echo"])
def test_a_plain_choice_pressed_as_a_group_is_taken_out_again(srv, job_apply_home, query):
    got, box = _hear(srv, "Careers Site", query)
    assert not got["ok"] and not got.get("group"), got
    assert not box.get("value"), (box, got)


def test_a_plain_choice_that_cannot_be_taken_out_is_asked_and_marked_wrong(srv, job_apply_home):
    got, box = _hear(srv, "Careers Site", "groups=site&plain=Job Search Website&nodel")
    assert not got["ok"] and not box.get("value") and box.get("invalid"), (box, got)


def test_a_known_groups_second_press_waits_on_what_the_first_selected(srv, job_apply_home):
    assert _hear(srv, "Job Boards", "groups=site&topsearch")[0].get("group") == "Job Boards"  # (entries learned)
    got, box = _hear(srv, "Indeed", "groups=site&topsearch&plain=Job Boards")
    assert not got["ok"] and not box.get("value"), (box, got)


@pytest.mark.parametrize("choice, own", [
    ("Web", False), ("Online / Web", False), ("Company Web", False), ("Web Site", True), ("Company Web Page", True),
    ("Web Portal", True), ("Company Website", True),
])
def test_web_alone_is_not_the_companys_site(choice, own):
    assert is_own_site(choice, "Example Market") is own


@pytest.mark.parametrize("here", [False, True])
def test_a_cards_key_from_another_page_stops_no_saved_answer(srv, job_apply_home, here):
    from unittest.mock import MagicMock

    from job_apply.autofill import norm
    from job_apply.pipeline import Run, _answers_page, once_key
    from job_apply.pipeline_filling import FillingMixin

    _person(job_apply_home)
    job = srv.add_job(url=fixture_url("site_words_listbox.html") + "?o=Company Career Site|Job Board", title="Clerk",
                      company="Example Market")["job"]
    run(srv.open_application(job["id"]))
    data = run(srv.browser.inspect())
    field = data["fields"][0]
    key = once_key({norm(field["label"])}, field)
    card = Run(job_id=job["id"])
    card.once[key] = "Job Board"
    card.once_page[key] = _answers_page(data) if here else ("https://example.com/page-one", ())
    desk = MagicMock(srv=srv)  # (the desk's notes and logs aren't looked at)
    run(FillingMixin._profile_fill(desk, card))
    assert run(srv.browser.inspect())["fields"][0].get("value") == ("Select One" if here else "Company Career Site")


@pytest.mark.parametrize("match", ["how did you hear", "How did you (hear|learn)"])
def test_a_hand_written_general_answer_is_the_persons_own(job_apply_home, match):
    _person(job_apply_home, "~")
    _kept({"match": match, "answer": "Job Board"})
    assert _resolved("Example Market", ["Job Board", "Company Career Site"]) == "Job Board"


def _to_next(srv, tmp_path, site, home, query, steps):  # noqa: F811
    """The job walked by the desk, each step the person's (a card's answer, or a pick by hand and Carry on), until the
    page after Next: what was asked last, and whether it got there."""
    _person(home)
    page = (FIXTURES / "workday_prompt_2026.html").read_text(encoding="utf-8")
    page = page.replace('data-automation-id="pageFooterNextButton">',
                        'data-automation-id="pageFooterNextButton" onclick="location.href=\'review.html\'">')
    (tmp_path / "job.html").write_text(page.replace('<input id="phone" type="text"',
                                                    '<input id="phone" value="555-0100" type="text"'), encoding="utf-8")
    review_page(tmp_path)
    job = srv.add_job(url=site + "job.html?" + query, title="Clerk", company="Example Market")["job"]
    desk = Desk(srv)
    got = {}

    async def main():
        desk.applier.start()
        try:
            r = desk.applier.enqueue(job["id"])
            await until_stopped(r)
            for how, value in steps:
                if "review" in r.page.url:
                    break
                if how == "card":
                    assert r.questions, (r.need, r.reason)
                    desk.answer(job["id"], [{"label": r.questions[0]["label"], "value": value, "remember": False}])
                else:
                    await r.page.click("#source--source")
                    await r.page.click(f"#popup [role=option]:has-text('{value}')")
                    await r.page.wait_for_timeout(200)
                    desk.applier.resume(job["id"])
                await until_stopped(r)
            got.update(url=r.page.url, need=r.need, reason=r.reason)
        finally:
            await desk.applier.stop()

    run(main())
    assert "review" in got["url"], got


@pytest.mark.parametrize("delete, how", [("&nodel&charm=600", "card"), ("&nodel&charm=600", "hand"),
                                         ("&nodel", "card")])
def test_the_choice_the_desk_pressed_can_be_the_persons_answer(srv, job_apply_home, tmp_path, site, delete, how):  # noqa: F811
    _to_next(srv, tmp_path, site, job_apply_home, "groups=site&plain=Job Search Website" + delete,
             [(how, "Job Search Website")])


def test_a_choice_already_shown_is_not_pressed_again(srv, job_apply_home):
    query = "groups=site&plain=Job Search Website&nodel"
    box = _hear(srv, "Careers Site", query)[1]
    got = run(srv.browser.fill([{"id": box["id"], "value": "Careers Site"}]))[0]
    assert not got["ok"] and "already" in got["error"], got
    got = run(srv.browser.fill([{"id": box["id"], "value": "Job Search Website"}]))[0]
    box = run(srv.browser.inspect())["fields"][0]
    assert got["ok"] and box.get("value") == "Job Search Website" and not box.get("invalid"), (got, box)
    got = run(srv.browser.fill([{"id": box["id"], "value": "Job Search Website"}]))[0]  # (and once more, unmarked)
    assert got["ok"] and run(srv.browser.inspect())["fields"][0].get("value") == "Job Search Website", got


@pytest.mark.parametrize("shift", ["Night (Fri 7pm - Mon 7am)", "Day (Mon 6am to Sun 6pm)",
                                   "Night (Thu 7:00 p.m. - Sat)"])
def test_hours_between_a_ranges_days_leave_it_a_range(shift):
    from job_apply.autofill import _says_weekend

    assert _says_weekend(shift)

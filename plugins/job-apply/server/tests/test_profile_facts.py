"""The Common questions card's yes/no facts about the person's background (config.PROFILE_FACTS): each saved to
profile.yaml as true or false, one path at a time, through /api/profile/fact; and counted with the bank's questions in
what Apply says first. Made-up people only: the repo is public."""

import yaml
from conftest import run
from test_desk import _client

from job_apply import config
from job_apply.desk import Desk

NO_FILE = "Set up your profile first."
NOT_HERE = "That question can't be answered here."
ASKED = [("background.relatives_at_employer", None), ("background.government_employee", None),
         ("background.military", None), ("history.us_military", None), ("history.us_government_employee", None),
         ("background.defense_department", None), ("background.restrictive_agreement", None),
         ("background.intellectual_property", None), ("background.outside_work", None),
         ("background.board_member", None), ("history.all_employers_listed", None),
         ("history.agency_or_contract_work", None)]


def _from_template(home) -> str:
    """The profile as setup writes it: the template, with its comments (and none of the facts answered)."""
    text = config.TEMPLATE_PROFILE.read_text(encoding="utf-8")
    (home / "profile.yaml").write_text(text, encoding="utf-8")
    return text


def _lines(text: str) -> list[str]:
    return text.splitlines()


def test_a_fact_saved_is_written_on_its_own_line_and_everything_else_stays(job_apply_home):
    """Test 1: "No" writes `relatives_at_employer: false` under background:, every other line and comment of the
    template kept; an empty answer writes it back to null."""
    before = _from_template(job_apply_home)
    config.save_profile_fact("background.relatives_at_employer", "No")
    after = (job_apply_home / "profile.yaml").read_text(encoding="utf-8")
    assert config.Profile.load().get("background.relatives_at_employer") is False
    changed = [(a, b) for a, b in zip(_lines(before), _lines(after), strict=True) if a != b]
    assert len(changed) == 1 and changed[0][1].startswith("  relatives_at_employer: false"), changed
    assert len(_lines(before)) == len(_lines(after))
    config.save_profile_fact("background.relatives_at_employer", "")
    again = (job_apply_home / "profile.yaml").read_text(encoding="utf-8")
    assert config.Profile.load().get("background.relatives_at_employer") is None
    assert yaml.safe_load(again) == yaml.safe_load(before)
    config.save_profile_fact("history.all_employers_listed", "No")
    assert config.Profile.load().get("history.all_employers_listed") is False


def test_a_fact_that_isnt_one_an_answer_that_isnt_yes_or_no_and_no_profile_are_refused(job_apply_home):
    before = _from_template(job_apply_home)
    for path, answer, said in [("settings.auto_submit_ats", "Yes", NOT_HERE), ("personal.first_name", "No", NOT_HERE),
                               ("background.military", "Maybe", "The answer has to be Yes or No.")]:
        try:
            config.save_profile_fact(path, answer)
        except ValueError as e:
            assert str(e) == said, e
        else:
            raise AssertionError(f"{path} {answer} was written")
    assert (job_apply_home / "profile.yaml").read_text(encoding="utf-8") == before
    (job_apply_home / "profile.yaml").unlink()
    try:
        config.save_profile_fact("background.military", "No")
    except ValueError as e:
        assert str(e) == NO_FILE, e
    else:
        raise AssertionError("saved with no profile")
    assert not (job_apply_home / "profile.yaml").exists()


def test_us_military_yes_says_military_service_and_it_cant_then_be_unsaid(job_apply_home):
    """Test 2: as setup keeps them together: the U.S. military "Yes" is `background.military: true` too, and that
    one can't then be said No."""
    _from_template(job_apply_home)
    config.save_profile_fact("history.us_military", "Yes")
    prof = config.Profile.load()
    assert prof.get("history.us_military") is True and prof.get("background.military") is True
    try:
        config.save_profile_fact("background.military", "No")
    except ValueError as e:
        assert str(e) == "You said you served in the U.S. military. Change that answer first.", e
    else:
        raise AssertionError("military service unsaid")
    assert config.Profile.load().get("background.military") is True
    config.save_profile_fact("history.us_military", "No")  # (changed first: then it can be)
    config.save_profile_fact("background.military", "No")
    assert config.Profile.load().get("background.military") is False


def test_the_fact_route_saves_with_the_key_and_only_the_facts(srv, job_apply_home):
    """Test 3: POST /api/profile/fact without the page's key is refused; with it, saves; another path of the profile
    (a setting) is refused and the file is unchanged."""
    before = _from_template(job_apply_home)
    desk = Desk(srv)
    desk.applier.start = lambda: None

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with _client(desk) as c:
                keyless = await c.post("/api/profile/fact", json={"key": "background.military", "answer": "No"})
                kept = (job_apply_home / "profile.yaml").read_text(encoding="utf-8")
                h = {"x-desk-token": desk.token}
                ok = await c.post("/api/profile/fact", headers=h, json={"key": "background.military", "answer": "No"})
                saved = (job_apply_home / "profile.yaml").read_text(encoding="utf-8")
                other = await c.post("/api/profile/fact", headers=h,
                                     json={"key": "settings.auto_submit_ats", "answer": "Yes"})
                number = await c.post("/api/profile/fact", headers=h, json={"key": "background.military", "answer": 1})
                return keyless, kept, ok, saved, other, number
        finally:
            await desk.stop()

    keyless, kept, ok, saved, other, number = run(go())
    assert keyless.status_code == 403 and kept == before
    assert ok.status_code == 200 and ok.json() == {"ok": True, "carried": []}, ok.json()
    assert yaml.safe_load(saved)["background"]["military"] is False
    assert other.status_code == 400 and other.json() == {"error": NOT_HERE}, other.json()
    assert number.status_code == 400
    assert (job_apply_home / "profile.yaml").read_text(encoding="utf-8") == saved  # (nothing else written)


def test_apply_counts_the_banks_questions_and_the_facts_together(srv, job_apply_home):
    """Test 4: with 2 of the bank's questions and 3 of the facts unanswered, the line is "Answer 5 common questions
    first? Each is one stop fewer."; with all answered, no line; the route that says it gives the count too."""
    from job_apply import autofill

    text = config.set_yaml_value(_from_template(job_apply_home), ("documents", "resume"),
                                 str(job_apply_home / "resume.pdf"))  # (with none there, that is said first)
    config.profile_path().write_text(text, encoding="utf-8")
    bank = autofill.common_questions(config.Profile.load())
    for q in bank[2:]:
        config.save_bank_answer(q["id"], (q.get("choices") or ["Yes"])[0] if q.get("kind") == "choice" else "30")
    for fact in config.profile_facts(config.Profile.load())[3:]:
        config.save_profile_fact(fact["key"], "No")
    desk = Desk(srv)
    desk.applier.start = lambda: None
    url = "https://boards.greenhouse.io/example/jobs/1"  # (no account, no code)
    desk.listings = [{"url": url, "ats": "greenhouse", "title": "Tech"}]
    assert desk.preflight([url]) == ["Answer 5 common questions first? Each is one stop fewer."]

    async def ask():
        await desk.start(port=0, open_browser=False)
        try:
            async with _client(desk) as c:
                return (await c.post("/api/preflight", headers={"x-desk-token": desk.token},
                                     json={"urls": [url]})).json()
        finally:
            await desk.stop()

    assert run(ask()) == {"lines": ["Answer 5 common questions first? Each is one stop fewer."], "questions": 5,
                          "no_resume": ""}
    config.save_profile_fact("background.relatives_at_employer", "No")
    config.save_profile_fact("background.government_employee", "No")
    config.save_profile_fact("background.military", "No")
    for q in bank[:2]:
        config.save_bank_answer(q["id"], (q.get("choices") or ["Yes"])[0] if q.get("kind") == "choice" else "30")
    assert desk.preflight([url]) == [] and desk.questions_left() == 0
    config.save_profile_fact("background.board_member", "")
    assert desk.preflight([url]) == ["Answer 1 common question first? Each is one stop fewer."]


def test_the_state_lists_the_twelve_facts_in_order_with_their_answers(srv, job_apply_home):
    """Test 5: state()["facts"] has each fact, in the card's order, with Yes, No or None."""
    _from_template(job_apply_home)
    config.save_profile_fact("background.military", "No")
    config.save_profile_fact("history.us_military", "No")
    config.save_profile_fact("background.board_member", "Yes")
    facts = Desk(srv).state()["facts"]
    assert [f["key"] for f in facts] == [k for k, _ in ASKED] and len(facts) == 12
    said = {f["key"]: f["answer"] for f in facts}
    assert said["background.military"] == "No" and said["history.us_military"] == "No"
    assert said["background.board_member"] == "Yes" and said["background.outside_work"] is None
    assert facts[0]["ask"] == "Do you have a relative or close friend working at any employer you might apply to?"
    assert all(set(f) - {"blocked"} == {"key", "ask", "answer", "group", "note"} for f in facts)


def test_the_gaps_list_each_unanswered_history_fact_once(job_apply_home):
    """The profile's gaps name the two new history facts with the U.S. service ones, each once."""
    _from_template(job_apply_home)
    gaps = [g for g in config.Profile.load().profile_gaps() if g.startswith("history:")]
    assert gaps == ["history: us_government_employee, us_military, all_employers_listed, agency_or_contract_work"]
    for fact in ("all_employers_listed", "agency_or_contract_work"):
        config.save_profile_fact(f"history.{fact}", "No")
    gaps = [g for g in config.Profile.load().profile_gaps() if g.startswith("history:")]
    assert gaps == ["history: us_government_employee, us_military"]


def _with_employers(home, names: list[str]) -> None:
    """The template's profile with one job at each of `names` (made-up employers)."""
    data = yaml.safe_load(_from_template(home))
    data["work_history"] = [{"company": n, "title": "Technician", "start": "2018-01", "end": "2019-01"} for n in names]
    (home / "profile.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _employer_fact() -> dict:
    return next(f for f in config.profile_facts(config.Profile.load()) if f["key"] == "history.all_employers_listed")


def test_the_employer_list_fact_shows_the_employers_and_waits_for_them(job_apply_home):
    """The review of A1: "every employer listed" with no employer in the profile let the desk answer No everywhere.
    The card's question names the employers the profile lists (at most 8, then how many more); with none, its row
    says to add them first, with nothing to choose, and a Yes is refused (a No can still be said)."""
    before = _from_template(job_apply_home)
    fact = _employer_fact()
    assert fact["ask"] == "Add your jobs to your profile first, then answer this." and fact["blocked"] is True, fact
    try:
        config.save_profile_fact("history.all_employers_listed", "Yes")
    except ValueError as e:
        assert str(e) == "Add your jobs to your profile first, then answer this.", e
    else:
        raise AssertionError("a whole list of no employers was saved")
    assert (job_apply_home / "profile.yaml").read_text(encoding="utf-8") == before
    _with_employers(job_apply_home, ["Northwind Litho"])
    assert _employer_fact()["ask"] == ("Your profile lists this employer: Northwind Litho. Is that every employer you "
                                       "have ever worked for, including agencies, temp work, internships and military "
                                       "service?")
    names = [f"Example Shop {n}" for n in range(1, 11)]
    _with_employers(job_apply_home, names)
    fact = _employer_fact()
    assert fact["ask"] == ("Your profile lists these employers: " + ", ".join(names[:8]) + " and 2 more. Is that "
                           "every employer you have ever worked for, including agencies, temp work, internships and "
                           "military service?") and "blocked" not in fact, fact
    config.save_profile_fact("history.all_employers_listed", "Yes")
    assert config.Profile.load().get("history.all_employers_listed") is True


def test_each_groups_note_says_what_its_rule_does(job_apply_home):
    """The line above each group on the card, and what the rule that reads its facts does with a Yes and a No: the
    background's No answers every wording and its Yes asks; the U.S. service is given as it is; the employer list's
    Yes lets a No be given where the employer isn't on it, its No asks; agency work's No lets contract wordings be
    No too, its Yes asks each until the companies are listed."""
    from job_apply.autofill import resolve_field

    _from_template(job_apply_home)
    notes = {f["group"]: f["note"] for f in config.profile_facts(config.Profile.load())}
    assert notes == {
        "background": "A No answers every wording of the question. A Yes leaves each one to you, since employers ask "
                      "for details.",
        "service": "Your answer is given as it is.",
        "employers": 'Yes lets the desk answer "No" when an employer isn\'t on your list. No leaves each one to you.',
        "agency": 'No lets the desk answer "No" to contract, agency, temp and intern wordings too. Yes asks where that '
                  "work was: with that list whole, the desk answers from it."}
    groups = {f["key"]: f["group"] for f in config.profile_facts(config.Profile.load())}
    assert [k for k, g in groups.items() if g != "background"] == [
        "history.us_military", "history.us_government_employee", "history.all_employers_listed",
        "history.agency_or_contract_work"]

    def said(label, data, company="Micron"):
        got = resolve_field({"id": "1", "label": label, "kind": "radio_group", "value": "", "options": ["Yes", "No"]},
                            config.Profile(data), {"company": company})
        return got and got.value

    job = [{"company": "Example Fab", "title": "Technician", "start": "2018-01", "end": "2019-01"}]
    # the background: a No answers each wording, a Yes leaves it
    for asked in ("Do you have any relatives employed by Micron?", "Are any of your family members working at Micron?"):
        assert said(asked, {"background": {"relatives_at_employer": False}}) == "No", asked
        assert said(asked, {"background": {"relatives_at_employer": True}}) is None, asked
    # the U.S. service: as it is
    for answer, word in ((True, "Yes"), (False, "No")):
        assert said("Have you ever served in the U.S. military?", {"history": {"us_military": answer}}) == word
    # the employer list
    whole = {"all_employers_listed": True, "agency_or_contract_work": False}
    assert said("Have you ever worked for Micron?", {"work_history": job, "history": whole}) == "No"
    assert said("Have you ever worked for Micron?",
                {"work_history": job, "history": {**whole, "all_employers_listed": False}}) is None
    # agency work
    contract = "Have you ever worked for Micron as a contractor or temp?"
    assert said(contract, {"work_history": job, "history": whole}) == "No"
    for asked in (contract, "Have you ever worked for Micron?"):
        assert said(asked, {"work_history": job, "history": {**whole, "agency_or_contract_work": True}}) is None

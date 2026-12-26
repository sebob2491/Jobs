"""Ranking openings against the applicant's profile."""

import asyncio
from datetime import date

import httpx
import pytest

from job_apply.config import Profile
from job_apply.postings import Posting
from job_apply.search import all_alternatives, alternatives
from job_apply.recommend import (applicant_degree, applicant_years, days_since, recommend, requirements, score_listing,
                                 target_location, target_query, title_level)

TODAY = date(2026, 10, 6)


def tech(**over) -> Profile:
    """An equipment technician with an Associate's and about 3 years."""
    data = {
        "personal": {"address": {"city": "Phoenix", "state": "AZ"}},
        "work_authorization": {"us_person": True},
        "education": {"highest_degree": "Associate of Science"},
        "work_history": [{"title": "Equipment Technician", "company": "Intel", "start": "2023-07", "end": "present"},
                         {"title": "Tech Support", "company": "Freelance", "start": "Jan 2022", "end": "06/2023"}],
        "preferences": {"titles": ["Field Service Engineer", "Equipment Technician"],
                        "locations": ["Phoenix, AZ", "Chandler, AZ"], "willing_to_travel": "Yes, up to 75%"},
    }
    for k, v in over.items():
        data[k] = v
    return Profile(data)


def test_profile_targets():
    p = tech()
    assert target_query(p) == "Field Service Engineer | Equipment Technician"
    assert target_location(p) == "AZ"
    assert target_location(Profile({"personal": {"address": {"state": "Texas"}}})) == "Texas"
    assert "field service" in target_query(Profile({}))  # sensible defaults
    assert applicant_years(p, TODAY) == 4.7  # 39 months at Intel + 17 freelance
    assert applicant_years(Profile({"experience": {"total_years": 2}})) == 2.0
    assert applicant_degree(p) == "associate"


def test_dates_and_levels():
    assert days_since("Posted Today", TODAY) == 0
    assert days_since("Posted 3 Days Ago", TODAY) == 3
    assert days_since("Posted 30+ Days Ago", TODAY) == 31  # more than 30: none of the "this month" credit
    assert days_since("2026-09-29", TODAY) == 7
    assert days_since("2026-08-27T13:47:52-04:00", TODAY) == 40
    assert days_since("10/02/2026", TODAY) == 4
    assert days_since("whenever", TODAY) is None
    assert title_level("Field Service Engineer II") == 2
    assert title_level("FSE 3 - Etch") == 3
    assert title_level("Field Service Engineer") is None


LAM_EARLY = """Minimum Qualifications
- Bachelor's degree in Engineering, Physics, or a related field.
- Experience with semiconductor equipment.
Preferred Qualifications
- 2+ years of experience in a fab environment."""

LAM_FSE2 = """What you need
- Bachelor's degree with 2+ years of related experience; or equivalent work experience.
- Willingness to travel up to 50% of the time, domestic and international.
- Must be a U.S. person due to export control regulations."""

INTEL_MTE = """Minimum qualifications:
- Associate's degree in a STEM field with 2+ years of experience in equipment maintenance, OR
- High school diploma or GED with 2.5+ years of experience in equipment maintenance.
Preferred qualifications:
- Bachelor's degree in engineering.
Shift 5: 12-hour days. Wear safety glasses and ear plugs."""

DEFENSE = """Requirements:
- 5-8 years of experience with test equipment.
- Active Secret clearance required.
Bachelor's degree preferred"""


def test_requirements_from_posting_text():
    early = requirements(LAM_EARLY)
    assert early["degree"] == "bachelor" and not early["degree_or_equivalent"]
    assert early["years"] is None  # the 2 years are only preferred
    fse2 = requirements(LAM_FSE2)
    assert fse2["degree"] == "bachelor" and fse2["degree_or_equivalent"]
    assert fse2["years"] == 2 and fse2["travel"] == 50 and fse2["us_person"]
    mte = requirements(INTEL_MTE)
    assert mte["degree"] == "high_school" and mte["years"] == 2  # the lowest path counts
    assert mte["shifts"] and not mte["us_person"]  # ear plugs aren't export rules
    defense = requirements(DEFENSE)
    assert defense["clearance"] and defense["years"] == 5 and defense["degree"] is None
    assert requirements("Ability to obtain a security clearance.")["clearance_later"]
    assert requirements("Requirements:\n- Valid driver\u2019s license and a clean driving record.")["drivers_license"]
    assert not requirements("Requirements:\n- 2+ years.\nPreferred:\n- Valid driver's license.")["drivers_license"]
    assert not requirements("Requirements:\n- A driver's license is not required.")["drivers_license"]
    assert requirements("Requirements:\n- Valid driver's license required; prior experience not required.")[
        "drivers_license"]
    assert not requirements("Requirements:\n- This role does not require a driver's license.")["drivers_license"]


def test_scores_read_like_the_brief():
    p = tech()
    fse2 = score_listing({"title": "Field Service Engineer 2", "location": "US-AZ-Chandler (1002)",
                          "posted": "2026-10-01"},
                         p, LAM_FSE2, TODAY)
    early = score_listing({"title": "Field Service Engineer, Early Career Opportunity", "location": "US-AZ-Chandler",
                           "posted": "2026-07-23"}, p, LAM_EARLY, TODAY)
    mte = score_listing({"title": "Manufacturing Equipment Technician (MTE)", "location": "US, Arizona, Phoenix",
                         "posted": "Posted 8 Days Ago"}, p, INTEL_MTE, TODAY)
    senior = score_listing({"title": "Senior Field Service Engineer", "location": "Phoenix, AZ"}, p, today=TODAY)
    accountant = score_listing({"title": "Accountant", "location": "Phoenix, AZ"}, p, today=TODAY)
    assert fse2.recommended and mte.recommended
    assert "asks for a Bachelor's or equivalent experience (you have an Associate's)" in fse2.concerns
    assert "requires a Bachelor's (you have an Associate's)" in early.concerns
    assert early.score < fse2.score and early.score < mte.score
    assert "title matches “Field Service Engineer”" in fse2.reasons and "in Chandler" in fse2.reasons
    assert any("senior-level" in c for c in senior.concerns)
    assert not accountant.recommended and "not one of your target titles" in accountant.concerns
    cleared = score_listing({"title": "Field Service Engineer"}, p, DEFENSE, TODAY)
    assert cleared.blocked and not cleared.recommended
    not_us = score_listing({"title": "Field Service Engineer"}, tech(work_authorization={"us_person": False}),
                           LAM_FSE2, TODAY)
    assert not_us.blocked and "export-controlled: U.S. persons only" in not_us.concerns
    far = score_listing({"title": "Field Service Engineer"}, tech(preferences={"willing_to_travel": "up to 25%"}),
                        LAM_FSE2, TODAY)
    assert "up to 50% travel (you said 25%)" in far.concerns
    driving = LAM_FSE2 + "\n- Valid driver's license required."
    no_license = tech(personal={"address": {"city": "Phoenix", "state": "AZ"}, "drivers_license": False})
    assert "requires a driver's license" in score_listing({"title": "Field Service Engineer"}, no_license, driving,
                                                          TODAY).concerns
    assert "requires a driver's license" not in score_listing({"title": "Field Service Engineer"}, p, driving,
                                                              TODAY).concerns


def test_recommend_reads_the_top_postings():
    p = tech()
    asked = {}

    async def search(query, location, limit):
        asked.update(query=query, location=location, limit=limit)
        return {"results": [
            {"company": "Lam Research", "title": "Field Service Engineer 2", "url": "https://x/fse2",
             "location": "Chandler, AZ", "posted": "2026-10-01"},
            {"company": "Lam Research", "title": "Field Service Engineer, Early Career", "url": "https://x/early",
             "location": "Chandler, AZ", "posted": "2026-07-23"},
            {"company": "Acme", "title": "Accountant", "url": "https://x/acct", "location": "Phoenix, AZ"},
        ], "errors": {"Broken Co": "SearchError: HTTP 500"}, "browser_only": [{"company": "TSMC Arizona"}]}

    texts = {"https://x/fse2": LAM_FSE2, "https://x/early": LAM_EARLY}
    read: list[str] = []

    async def fetch(url):
        read.append(url)
        if url not in texts:
            raise RuntimeError("unreadable")
        return Posting(url=url, description=texts[url], apply_url=url + "/apply")

    out = asyncio.run(recommend(p, search, limit_per_company=7, read_postings=2, fetch=fetch, today=TODAY))
    assert asked == {"query": "Field Service Engineer | Equipment Technician", "location": "AZ", "limit": 7}
    assert [r["title"] for r in out["results"]][0] == "Field Service Engineer 2"
    assert sorted(read) == ["https://x/early", "https://x/fse2"]  # only the top two
    top = out["results"][0]
    assert top["fit"]["recommended"] and top["posting"]["apply_url"] == "https://x/fse2/apply"
    assert out["results"][-1]["title"] == "Accountant" and not out["results"][-1]["fit"]["recommended"]
    assert (out["errors"] == {"Broken Co": "SearchError: HTTP 500"}
            and out["browser_only"] == [{"company": "TSMC Arizona"}])


def test_requirements_read_the_way_postings_write_them():
    # curly apostrophes (Workday, Oracle) and "A.S." are degrees too
    assert (requirements("Minimum Qualifications\n- Bachelor’s degree in Mechanical Engineering.")["degree"]
            == "bachelor")
    assert (requirements("Requirements\n- A.S. in electronics or 2+ years of military training.")["degree"]
            == "associate")
    assert requirements("Required: a degree in electrical engineering.")["degree"] == "bachelor"
    # only the preferred part of a sentence is skipped
    both = requirements("Qualifications\nBachelor's degree required, Master's preferred.")
    assert both["degree"] == "bachelor" and not both["degree_or_equivalent"]
    assert requirements("Bachelor's degree in engineering, physics, or a related field preferred.")["degree"] is None
    years = requirements("5+ years of experience required, Bachelor's preferred.")
    assert years["years"] == 5 and years["degree"] is None
    # a line that starts with "Experience" isn't a heading back to the required list
    sections = requirements("Preferred Qualifications\nExperience with vacuum pumps, Bachelor's degree.\n"
                            "Requirements:\nHigh school diploma or GED.")
    assert sections["degree"] == "high_school"
    # saying there's no clearance, or naming staff, isn't a clearance or export rule
    assert not requirements("No security clearance required.")["clearance"]
    assert not requirements("This role does not require a security clearance.")["clearance"]
    assert not requirements("Coordinate with various personnel across the fab.")["us_person"]
    assert requirements("Applicants must be U.S. persons.")["us_person"]


def test_requirements_in_markdown_and_beside_application_questions():
    lam = requirements("## Minimum qualifications\n* High school diploma or GED.\n"
                       "## Preferred qualifications\n* Bachelor's degree in engineering.\n* Active Secret clearance.")
    assert lam["degree"] == "high_school" and not lam["clearance"]
    bold = requirements("**Nice to have:**\nBachelor's degree.\n**Requirements:**\nAssociate's degree.")
    assert bold["degree"] == "associate"
    # Greenhouse's application questions are the form's, not the job's (ASM asks every applicant)
    asm = requirements("Requirements\n- 3+ years of field service experience.\n\nApplication questions:\n"
                       "- Are you a U.S. person under the U.S. Export Administration Regulation (EAR)?\n"
                       "- Do you hold an active security clearance?")
    assert not asm["us_person"] and not asm["clearance"] and asm["years"] == 3
    # Intel: one of several degrees
    assert (requirements("Minimum qualifications:\n- Associate's or Bachelor's degree in a STEM field.")["degree"]
            == "associate")


def test_the_way_around_a_degree_said_another_way_and_lists_that_arent_one():
    """The person this is for has no degree: a false "requires" hides a job they could have;
    a false "or equivalent" preselects one they can't."""
    def read(text):
        r = requirements("Qualifications\n" + text)
        return r["degree"], r["degree_or_equivalent"]
    assert read("- Bachelor's degree in Electronics.\nEquivalent combination of education and experience "
                "will be considered.") == ("bachelor", True)
    assert (read("- Bachelor's degree required. In lieu of a degree, 4 additional years of experience.")
            == ("bachelor", True))
    assert read("- Bachelor's degree; military experience may be substituted for the degree.") == ("bachelor", True)
    assert read("- Associate degree in electronics; relevant experience in lieu of a degree is acceptable, "
                "field service experience preferred.") == ("associate", True)
    assert read("- Bachelor's degree in EE, with hands-on experience troubleshooting electrical or "
                "mechanical systems.") == ("bachelor", False)
    assert read("- Bachelor's degree in engineering and Six Sigma or Lean certification.") == ("bachelor", False)
    # the preferred list's own sub-headings don't make it the required list again
    pref = requirements("Preferred Qualifications\nEducation\nBachelor's degree in engineering.\nExperience\n"
                        "5 years field service.")
    assert pref["degree"] is None


def test_degrees_with_other_ways_in():
    """Postings that take training, a certification or years of work instead of the degree
    (the wording of Applied Materials', ASM's and Onto's postings)."""
    for text in ("- Completion of an Associate degree, military technical training, field service experience, "
                 "or trade certification",
                 "- Technical school diploma or associate degree from a two\u2011year program in Electronics, or at "
                 "least three years of progressively responsible, hands\u2011on experience",
                 "- Alternatively: Associate degree or technical certification with 5+ years "
                 "of field service experience."):
        req = requirements("Qualifications\n" + text)
        assert req["degree"] == "associate" and req["degree_or_equivalent"], text
    ladder = requirements("Qualifications\n- Technical school diploma (2\u2011year program), OR BS with 1\u20133 years "
                          "of experience, OR 7+ years of relevant technical experience.")
    assert ladder["degree"] == "associate" and ladder["degree_or_equivalent"]
    hard = requirements("Qualifications\n- Completion of an Associate degree or Bachelors Degree")
    assert hard["degree"] == "associate" and not hard["degree_or_equivalent"]
    with_years = requirements("- Bachelor's degree and 3+ years of hands-on technical "
                              "experience in electronic systems.")
    assert with_years["degree"] == "bachelor" and not with_years["degree_or_equivalent"]


def test_a_degree_you_dont_have_is_not_preselected():
    """The person this is for has some college classes and no degree: a posting that
    requires a degree without "or equivalent" is shown, not preselected."""
    some_college = tech(education={"highest_degree": "Some college"})
    assert applicant_degree(some_college) == "high_school"
    unfinished = [{"school": "Example Community College", "major": "Electronics"}]
    assert applicant_degree(tech(education={}, education_history=unfinished)) == "high_school"
    assert applicant_degree(Profile({})) is None  # says nothing about schooling: nothing checked
    assert applicant_degree(Profile({"education": {"highest_degree": None, "school": None}})) is None  # the template
    as_req = "Requirements\n- Associate's degree in electronics.\n- 2+ years of experience."
    fit = score_listing({"title": "Equipment Technician", "location": "Chandler, AZ"}, some_college, as_req, TODAY)
    assert fit.blocked and not fit.recommended
    assert "requires an Associate's (you have a high school diploma)" in fit.concerns
    equivalent = "Requirements\n- Associate's degree or equivalent experience.\n- 2+ years of experience."
    ok = score_listing({"title": "Equipment Technician", "location": "Chandler, AZ"}, some_college, equivalent, TODAY)
    assert not ok.blocked and ok.recommended


def test_the_area_by_state_names_and_codes():
    assert target_location(Profile({"preferences": {"locations": ["Phoenix, Arizona", "Tempe, AZ 85281"]}})) == "AZ"
    assert target_location(Profile({"preferences": {"locations": ["Charleston, West Virginia"]}})) == "WV"


def test_a_posting_the_sites_own_area_filter_found_isnt_held_for_the_place_it_names():
    """Banner's Workday names a posting's place by its facility ("Banner Heart Hosp (6750 E Baywood Ave)"), on the
    posting's page too: found by the site's own Arizona filter (in_area, 0.3.177), it's never held as elsewhere; a
    posting whose page says another state still is."""
    p = tech()
    where = "Banner Heart Hosp (6750 E Baywood Ave)"

    async def search(query, location, limit):
        return {"results": [
            {"company": "Banner Health", "title": "Field Service Engineer 2", "url": "https://x/banner",
             "location": where, "in_area": True},
            {"company": "Moved Co", "title": "Field Service Engineer 2", "url": "https://x/elsewhere",
             "location": "Peoria, IL"}]}

    async def fetch(url):
        return Posting(url=url, description=LAM_FSE2, location=where if url == "https://x/banner" else "Peoria, IL")

    out = asyncio.run(recommend(p, search, read_postings=5, fetch=fetch, today=TODAY))
    fits = {r["url"]: r["fit"] for r in out["results"]}
    assert (not fits["https://x/banner"]["held"]
            and not any("says it's in" in c for c in fits["https://x/banner"]["concerns"])), fits
    assert (fits["https://x/elsewhere"]["held"]
            and "the posting says it's in Peoria, IL" in fits["https://x/elsewhere"]["concerns"])


def test_recommend_holds_postings_it_could_not_check():
    """Only postings whose requirements were read are preselected; one whose posting says
    it's in another state isn't either."""
    p = tech()

    async def search(query, location, limit):
        return {"results": [
            {"company": "Lam Research", "title": "Field Service Engineer 2", "url": "https://x/fse2",
             "location": "Chandler, AZ"},
            {"company": "Acme", "title": "Field Service Engineer", "url": "https://x/unread",
             "location": "Phoenix, AZ"},
            {"company": "Moved Co", "title": "Field Service Engineer", "url": "https://x/elsewhere",
             "location": "3 Locations"},
            # a page that builds itself with script: read, but no posting in it
            {"company": "Script Co", "title": "Field Service Engineer", "url": "https://x/blank",
             "location": "Tempe, AZ"},
        ]}

    async def fetch(url):
        if url == "https://x/unread":
            raise RuntimeError("unreadable")
        where = "Peoria, IL" if url == "https://x/elsewhere" else "Chandler, AZ"
        return Posting(url=url, description="" if url == "https://x/blank" else LAM_FSE2, location=where)

    # only one posting is read by rank, but every one that would be preselected is read too
    out = asyncio.run(recommend(p, search, read_postings=1, fetch=fetch, today=TODAY))
    fits = {r["url"]: r["fit"] for r in out["results"]}
    assert fits["https://x/fse2"]["recommended"]
    assert not fits["https://x/unread"]["recommended"] and fits["https://x/unread"]["held"]
    assert "posting not read yet: its requirements are unchecked" in fits["https://x/unread"]["concerns"]
    assert not fits["https://x/blank"]["recommended"] and fits["https://x/blank"]["held"]
    assert "the posting's text couldn't be read: its requirements are unchecked" in fits["https://x/blank"]["concerns"]
    assert not fits["https://x/elsewhere"]["recommended"]
    assert "the posting says it's in Peoria, IL" in fits["https://x/elsewhere"]["concerns"]


def test_a_listing_without_a_date_takes_its_postings():
    """EY's SuccessFactors list and iCIMS portals' lists give no date, so their openings got no
    "posted this week" credit beside the others' (a live Find jobs run, Oct 2026). A read
    posting's own date (its datePosted) counts when the list had none, and never over the list's."""
    p = tech()

    async def search(query, location, limit):
        return {"results": [
            {"company": "EY", "title": "Field Service Engineer", "location": "Phoenix, AZ", "url": "https://x/undated"},
            {"company": "KLA", "title": "Field Service Engineer", "location": "Phoenix, AZ", "url": "https://x/dated",
             "posted": "2026-07-01"}]}

    async def fetch(url):
        return Posting(url=url, description=LAM_FSE2, posted_at="2026-10-02T00:00:00Z")

    out = asyncio.run(recommend(p, search, read_postings=2, fetch=fetch, today=TODAY))
    fits = {r["url"]: r["fit"] for r in out["results"]}
    assert "posted this week" in fits["https://x/undated"]["reasons"], fits["https://x/undated"]
    assert "posted over two months ago" in fits["https://x/dated"]["concerns"], fits["https://x/dated"]


def test_a_posting_that_wont_read_is_read_from_the_employers_own_page():
    """A Jibe site's opening links to its iCIMS posting, which turns away plain requests (HTTP
    405); its page on the employer's site describes it too. It's still applied for on iCIMS."""
    p = tech()

    async def search(query, location, limit):
        return {"results": [{"company": "Sprouts", "title": "Field Service Engineer 2", "location": "Phoenix, AZ",
                             "url": "https://x.icims.com/jobs/1/job", "company_url": "https://jobs.x.com/jobs/1"}]}

    read: list[str] = []

    async def fetch(url):
        read.append(url)
        if "icims" in url:
            raise RuntimeError("HTTP 405")
        return Posting(url=url, description=LAM_FSE2, apply_url="https://x.icims.com/jobs/login?loginOnly=1")

    out = asyncio.run(recommend(p, search, read_postings=1, fetch=fetch, today=TODAY))
    top = out["results"][0]
    assert read == ["https://x.icims.com/jobs/1/job", "https://jobs.x.com/jobs/1"]
    assert top["posting"]["description"] == LAM_FSE2 and top["posting"]["apply_url"] == "https://x.icims.com/jobs/1/job"


HR_POSTING = """Minimum Qualifications
Bachelor's degree in any field.
1+ years of office experience.
"""


def test_a_title_sharing_only_a_generic_word_isnt_preselected():
    """A made-up HR applicant's "HR Coordinator" target made "Associate Clinical Research
    Coordinator" and "Enrollment Coordinator" (fresh, in Phoenix, requirements met) preselected
    at 80 (a live Find jobs run on the Phoenix list, Oct 2026). "Coordinator" says nothing of
    the work; "Field" in "Field Engineer" does, for a field service target, and "HR",
    "Human Resources" or "Recruiting" do for HR targets."""
    hr = tech(preferences={"titles": ["HR Generalist", "Recruiter", "HR Coordinator"], "locations": ["Phoenix, AZ"]},
              education={"highest_degree": "Bachelor's Degree"})
    fresh = {"location": "Phoenix, AZ", "posted": "2026-10-05"}
    off = score_listing({**fresh, "title": "Associate Clinical Research Coordinator"}, hr, HR_POSTING, today=TODAY)
    assert not off.recommended and "not one of your target titles" in off.concerns
    on = score_listing({**fresh, "title": "HR Coordinator II"}, hr, HR_POSTING, today=TODAY)
    assert on.recommended
    near = score_listing({**fresh, "title": "Field Engineer"}, tech(), today=TODAY)
    assert "not one of your target titles" not in near.concerns  # near a field service target
    for title in ("HR Assistant", "Human Resources Assistant", "Recruiting Coordinator"):
        assert "not one of your target titles" not in score_listing({**fresh, "title": title}, hr).concerns, title
    assert "not one of your target titles" in score_listing({**fresh, "title": "Enrollment Coordinator"}, hr).concerns


def test_an_account_specialist_isnt_near_an_accountant():
    """A made-up finance applicant's "Accountant" target made JPMorgan Chase's "Credit Card
    Customer Service Account Specialist I" (fresh, in Tempe) preselected at 75 (a live Find jobs
    run on the Phoenix list, Oct 2026): "Account" was taken for accounting's first letters."""
    fin = tech(preferences={"titles": ["Financial Analyst", "Accountant"], "locations": ["Phoenix, AZ"]})
    fresh = {"location": "Tempe, AZ", "posted": "2026-10-05"}
    off = score_listing({**fresh, "title": "Credit Card Customer Service Account Specialist I"}, fin, today=TODAY)
    assert not off.recommended and "not one of your target titles" in off.concerns
    for title in ("Accounts Payable Specialist", "Accounts Receivable Clerk", "Accounting Manager", "Finance Manager"):
        assert "not one of your target titles" not in score_listing({**fresh, "title": title}, fin).concerns, title
    for title in ("Key Accounts Manager", "National Accounts Representative"):  # a customer's accounts too
        assert "not one of your target titles" in score_listing({**fresh, "title": title}, fin).concerns, title
    sales = tech(preferences={"titles": ["Account Manager"], "locations": ["Phoenix, AZ"]})
    for title in ("Account Executive", "Key Accounts Manager"):
        assert "not one of your target titles" not in score_listing({**fresh, "title": title}, sales).concerns, title
    assert "not one of your target titles" in score_listing({**fresh, "title": "Staff Accountant"}, sales).concerns


def test_a_job_away_from_the_persons_places_says_so():
    """Freeport-McMoRan's Accountant I openings at its Bagdad and Morenci mines, hours from
    Phoenix, were preselected at 85 for a made-up finance applicant who named Phoenix, Tempe and
    Chandler (a live Find jobs run, Oct 2026). Away from the person's metro area, a job says so,
    and isn't preselected for someone who'd rather not relocate. Remote jobs, state-only places
    and lists of many places aren't judged."""
    places = {"titles": ["Accountant"], "locations": ["Phoenix, AZ", "Tempe, AZ", "Chandler, AZ"]}
    stays = tech(preferences={**places, "willing_to_relocate": False})
    moves = tech(preferences={**places, "willing_to_relocate": True})
    fresh = {"title": "Accountant I", "posted": "2026-10-05"}
    mine = {**fresh, "location": "Bagdad, AZ, US, 86321"}
    far = score_listing(mine, stays, today=TODAY)
    assert not far.recommended and any("Bagdad, AZ" in c and "relocate" in c for c in far.concerns), far
    moving = score_listing(mine, moves, today=TODAY)
    assert moving.recommended and any("Bagdad, AZ" in c for c in moving.concerns), moving
    for where in ("Mesa, AZ", "Remote, AZ, United States", "Dallas, TX, US, 75270 (+80 more); Arizona", "2 Locations",
                  "Arizona", "AZ - Scottsdale Corporate", "tucson-az; Phoenix, AZ"):
        fit = score_listing({**fresh, "location": where}, stays, today=TODAY)
        assert fit.recommended and not any("away from" in c for c in fit.concerns), (where, fit)
    assert any("Tucson, AZ" in c
               for c in score_listing({**fresh, "location": "tucson-az"}, stays, today=TODAY).concerns)
    # iCIMS writes the country and state first
    assert any("Bagdad, AZ" in c
               for c in score_listing({**fresh, "location": "US-AZ-Bagdad"}, stays, today=TODAY).concerns)
    for where in ("US-AZ-Ahwatukee", "US-AZ-Phoenix | US-TX-Austin"):
        assert score_listing({**fresh, "location": where}, stays, today=TODAY).recommended, where


def test_a_posting_asking_for_far_more_experience_isnt_preselected():
    """A "Human Resources Business Partner" posting asked a made-up applicant with about 5 years
    for 10+, and was still preselected at 83 (a live Find jobs run, Oct 2026). Far short, it's
    shown but not preselected; a little short, it only scores lower; years that are the other
    way to a degree the applicant has ("a Bachelor's or 4 years") hold nothing back."""
    hr = tech(preferences={"titles": ["Human Resources"], "locations": ["Phoenix, AZ"]})
    job = {"title": "Human Resources Business Partner", "location": "Phoenix, AZ", "posted": "2026-10-05"}
    far = score_listing(job, hr, "Requirements\n10+ years of HR experience.\n", today=TODAY)
    assert far.blocked and not far.recommended and any("10+ years" in c for c in far.concerns)
    near = score_listing(job, hr, "Requirements\n5+ years of HR experience.\n", today=TODAY)
    assert not near.blocked and near.recommended
    grad = tech(preferences={"titles": ["Human Resources"], "locations": ["Phoenix, AZ"]},
                education={"highest_degree": "Bachelor's Degree"},
                work_history=[{"title": "HR Assistant", "company": "Example", "start": "2026-04", "end": "present"}])
    either = score_listing(job, grad, "Requirements\nBachelor's degree or 4 years of related experience.\n",
                           today=TODAY)
    assert not either.blocked and either.recommended


def test_a_posting_that_turns_away_plain_requests_is_read_the_hard_way_last():
    """Aerotek's and TEKsystems' iCIMS postings answer plain requests with HTTP 405, so their
    entry-level recruiter openings (an HR applicant's best matches, live, Oct 2026) were never
    read, so never preselected. They're read by `fetch_hard` (the desk's browser), after the
    plain read and the employer's own page."""
    p = tech()

    async def search(query, location, limit):
        return {"results": [
            {"company": "Aerotek", "title": "Field Service Engineer 2", "location": "Tempe, AZ",
             "url": "https://careers-x.icims.com/jobs/1/job"},
            {"company": "Sprouts", "title": "Field Service Engineer 2", "location": "Phoenix, AZ",
             "url": "https://y.icims.com/jobs/2/job", "company_url": "https://jobs.y.com/jobs/2"}]}

    order: list[str] = []

    async def fetch(url):
        order.append(url)
        if "icims" in url:
            raise RuntimeError("HTTP 405")
        return Posting(url=url, description=LAM_FSE2)

    async def hard(url):
        order.append("hard " + url)
        return Posting(url=url, description=LAM_FSE2, apply_url=url)

    out = asyncio.run(recommend(p, search, read_postings=2, fetch=fetch, fetch_hard=hard, today=TODAY))
    assert {r["company"]: r["posting"]["description"] == LAM_FSE2 for r in out["results"]} == {"Aerotek": True,
                                                                                               "Sprouts": True}
    assert (order.index("https://careers-x.icims.com/jobs/1/job")
            < order.index("hard https://careers-x.icims.com/jobs/1/job"))
    assert "hard https://y.icims.com/jobs/2/job" not in order  # its employer's own page read it first


def test_a_reading_with_no_posting_text_falls_through_and_hard_reads_are_few():
    """A page that answers with its menu and no posting (one that builds itself with script) is
    no reading: the next way is tried. Hard reads (the desk's browser, shared with the
    applications) come one at a time, a few, and a portal that turned one away isn't asked
    again."""
    p = tech()
    rows = [{"company": "A", "title": "Field Service Engineer 2", "location": "Tempe, AZ",
             "url": "https://a.icims.com/jobs/1/job", "company_url": "https://jobs.a.com/jobs/1"}]
    rows += [{"company": "B", "title": "Field Service Engineer 2", "location": "Tempe, AZ",
              "url": f"https://b.icims.com/jobs/{n}/job"} for n in range(5)]
    hard_asked: list[str] = []

    async def search(query, location, limit):
        return {"results": rows}

    async def fetch(url):
        if "icims" in url:
            raise RuntimeError("HTTP 405")
        return Posting(url=url, description="Menu | Jobs | Sign in")  # no posting text

    async def hard(url):
        hard_asked.append(url)
        if "b.icims" in url:
            raise RuntimeError("the portal is down")
        return Posting(url=url, description=LAM_FSE2, apply_url=url)

    out = asyncio.run(recommend(p, search, read_postings=10, fetch=fetch, fetch_hard=hard, today=TODAY))
    a = next(r for r in out["results"] if r["company"] == "A")
    assert a["posting"]["description"] == LAM_FSE2  # its own page's menu fell through to the hard read
    assert len([u for u in hard_asked if "b.icims" in u]) == 1  # turned away once: not asked again


def test_the_review_of_oct_15s_reading_slips():
    """A posting that says a degree is NOT required asked for it; "EAR protection" (the safety gear, in capitals) read
    as export control; "eligible for a Secret clearance" read as one needed now; and Phoenixville, PA was
    "in Phoenix"."""
    for text in ("A bachelor's degree is not required for this role.",
                 "This role does not require a bachelor's degree."):
        assert requirements(text)["degree"] is None, text
    assert requirements("A bachelor's degree is required.")["degree"] == "bachelor"
    # (the review of 0.3.187: only the degree said not required is dropped)
    for text in ("Bachelor's degree required; an advanced degree is not required.",
                 "Master's degree not required; Bachelor's degree required.",
                 "Bachelor's degree in engineering required (a Master's degree is not required)."):
        assert requirements(text)["degree"] == "bachelor", text
    assert (requirements("A degree is not required, but a high school diploma or GED is required.")["degree"]
            == "high_school")
    assert not requirements("EAR/hearing protection required.")["us_person"]
    for text in ("Must be eligible for a Top Secret clearance.", "Eligible to hold a DoD Secret clearance."):
        got = requirements(text)
        assert (got["clearance"], got["clearance_later"]) == (False, True), text
    assert not requirements("Must wear EAR protection and safety glasses at all times.")["us_person"]
    assert not requirements("EAR plugs provided.")["us_person"]
    assert requirements("Access to technology controlled under the EAR.")["us_person"]
    later = requirements("Must be eligible for a Secret clearance.")
    assert (later["clearance"], later["clearance_later"]) == (False, True)
    assert requirements("Requires an active Secret clearance.")["clearance"]
    prof = Profile({"preferences": {"locations": ["Phoenix, AZ"], "titles": ["Technician"]}})
    away = score_listing({"title": "Technician", "company": "Example", "location": "Phoenixville, PA"}, prof)
    assert "in Phoenix" not in away.reasons, away.reasons
    assert "in Phoenix" in score_listing({"title": "Technician", "company": "Example", "location": "Phoenix, AZ"},
                                         prof).reasons


@pytest.mark.parametrize("entry, highest", [
    ({"school": "Example State University", "degree": "BS Electrical Engineering", "start": 2023, "end": 2099}, None),
    ({"school": "Example State University", "degree": "BS Electrical Engineering", "start": 2023,
      "end": "present"}, None),
    ({"school": "Example State University", "degree": "BS Electrical Engineering", "start": 2016, "end": 2020}, None),
    ({"school": "Example State University", "degree": "", "start": 2016, "end": 2020}, "Bachelor's (in progress)"),
])
def test_a_degree_still_under_way_is_not_counted_as_had(entry, highest):
    """The ranking counted a Bachelor's still under way (a school ending later or "present", or "Bachelor's (in
    progress)") as had, and called the person qualified for postings that require one (the review of Oct 15)."""
    prof = Profile({"education": {"highest_degree": highest} if highest else {}, "education_history": [entry]})
    finished = entry["end"] == 2020 and entry["degree"]
    assert applicant_degree(prof) == ("bachelor" if finished else "high_school")


def test_a_title_written_short_is_near_its_whole_word_and_only_that():
    """The review of 0.3.189: reading a title's short words ("Tech", "Acct") as whole ones also gave every target its
    short words, so any title with "Tech" in it was near an Equipment Technician target ("Tech Sales Representative"
    preselected at 70) and "Key Acct Exec" near an Accountant one (90). A title's short word counts as its whole word
    only, a target never takes in short ones, "Tech" is a technician's only where a technician's title puts it, and
    "Acct" is an Account's."""
    fresh = {"location": "Phoenix, AZ", "posted": "2026-10-05"}
    p = tech()
    for title in ("Tech Sales Representative", "Tech Lead, Platform", "Tech Program Manager", "Ed Tech Coordinator",
                  "Recruiter - Tech", "Tech/Data Recruiter", "Account Executive - Ed Tech", "Adjunct Faculty - ENG"):
        listing = score_listing({**fresh, "title": title}, p, today=TODAY)
        assert not listing.recommended and "not one of your target titles" in listing.concerns, title
    for title in ("Equipment Tech II", "Field Service Engr"):
        assert "not one of your target titles" not in score_listing({**fresh, "title": title}, p).concerns, title
    fin = tech(preferences={"titles": ["Accountant", "Financial Analyst"], "locations": ["Phoenix, AZ"]})
    for title in ("Key Acct Exec", "Sr Acct Mgr"):
        listing = score_listing({**fresh, "title": title}, fin, today=TODAY)
        assert not listing.recommended and "not one of your target titles" in listing.concerns, title
    # (a manager's title written short is a senior one too: "Engr Mgr" as "Engineering Manager", the review's)
    assert score_listing({**fresh, "title": "Engr Mgr"}, p).score == \
        score_listing({**fresh, "title": "Engineering Manager"}, p).score


NEEDS_MUCH = """Requirements
- Bachelor's degree in Electrical Engineering required.
- 8+ years of experience with semiconductor equipment.
- Active Secret clearance required.
- U.S. persons only (ITAR).
- Up to 90% travel.
- Rotating 12-hour night shifts and weekends.
- A valid driver's license is required."""


@pytest.mark.parametrize("title, place, posted, text, who", [
    ("Field Service Engineer", "Phoenix, AZ", "Posted Today", LAM_EARLY, {}),  # a title match, near, fresh
    ("Field Engineer", "Chandler, AZ", "Posted 20 Days Ago", "", {}),  # near a target title, posted this month
    ("Accountant", "Austin, TX", "2026-06-01", "", {}),  # not a target, away, old
    ("Senior Field Service Engineer III", "Phoenix, AZ", "", "", {}),  # senior
    ("Equipment Technician 3", "Bagdad, AZ", "", "", {}),  # a level 3 role, far from the places named
    ("Equipment Technician Intern", "Bagdad, AZ", "2026-01-02", NEEDS_MUCH,  # down to 0: kept within 0 to 100
     {"preferences": {"titles": ["Equipment Technician"], "locations": ["Phoenix, AZ"], "willing_to_relocate": False,
                      "willing_to_travel": False, "flexible_schedule": False},
      "work_authorization": {"us_person": False}, "personal": {"drivers_license": False}}),
    ("Junior Equipment Technician", "Phoenix, AZ", "Posted Today", "Requirements\n- Bachelor's degree required.\n"
     "- 1+ years of experience in a fab.", {"experience": {"total_years": 1}, "education": {"highest_degree": "BS"}}),
])
def test_a_scores_parts_add_up_to_it(title, place, posted, text, who):
    """Code review, worth building 9: the desk shows how each opening's score adds up ("title matches +25, in Phoenix
    +5, ..."), from score_listing's own parts, never worked out again in the page: the start, each point added or taken
    off with what for, and, where the score had to be kept within 0 to 100, that too. They sum to the score. The
    desk's Not interested in an employer takes 10 off its other openings, said as a part as well."""
    from job_apply.recommend import NOT_INTERESTED_COMPANY, START, not_interested_in

    fit = score_listing({"title": title, "location": place, "posted": posted}, tech(**who), text, today=TODAY)
    assert fit.parts[0] == {"why": "start", "points": START}
    assert sum(p["points"] for p in fit.parts) == fit.score, fit.parts
    assert len(fit.parts) > 2 and all(p["points"] for p in fit.parts[1:]), fit.parts
    said = fit.to_dict()
    assert said["parts"] == fit.parts
    lower = not_interested_in(said, "Example Fab")
    assert lower["parts"][-1] == {"why": "you said not interested in Example Fab",
                                  "points": max(0, fit.score - NOT_INTERESTED_COMPANY) - fit.score}
    assert sum(p["points"] for p in lower["parts"]) == lower["score"] == max(0, fit.score - NOT_INTERESTED_COMPANY)
    assert lower["recommended"] == (fit.recommended and lower["score"] >= 60)
    assert said["score"] == fit.score  # (the fit it was given is as it was)


def test_a_score_kept_within_0_to_100_says_so_among_its_parts():
    capped = score_listing({"title": "Junior Equipment Technician", "location": "Phoenix, AZ",
                            "posted": "Posted Today"},
                           tech(experience={"total_years": 1}, education={"highest_degree": "BS"}),
                           "Requirements\n- Bachelor's degree required.\n- 1+ years of experience in a fab.",
                           today=TODAY)
    assert capped.score == 100 and capped.parts[-1]["why"] == "kept within 0 to 100" and capped.parts[-1]["points"] < 0
    floored = score_listing({"title": "Equipment Technician Intern", "location": "Bagdad, AZ", "posted": "2026-01-02"},
                            tech(work_authorization={"us_person": False}), NEEDS_MUCH, today=TODAY)
    assert floored.score == 0 and floored.parts[-1] == {"why": "kept within 0 to 100",
                                                         "points": -sum(p["points"] for p in floored.parts[:-1])}


def test_pay_that_meets_the_desired_salary_adds_five_and_pay_not_listed_takes_nothing():
    """The design of Oct 18, F1: +5 "pay meets your desired $X" only when preferences.desired_salary is set and the
    listed pay reaches it; never a minus, for pay below it or not listed."""
    listing = {"title": "Equipment Technician", "location": "Phoenix, AZ", "posted": "2026-10-01"}
    paid = {**listing, "pay_min": 26, "pay_max": 28, "pay_period": "hour", "pay_source": "text",  # (≈$58,240 at most)
            "pay_sure": True}
    wants = tech(preferences={**tech().get("preferences"), "desired_salary": "$55,000"})
    plain = score_listing(listing, wants, today=TODAY)
    met = score_listing(paid, wants, today=TODAY)
    assert met.score == plain.score + 5 and "pay meets your desired $55,000" in met.reasons
    assert {"why": "pay meets your desired $55,000", "points": 5} in met.parts
    # below what's wanted, or with nothing wanted: no plus and no minus
    high = tech(preferences={**tech().get("preferences"), "desired_salary": "90k"})
    assert score_listing(paid, high, today=TODAY).score == score_listing(listing, high, today=TODAY).score
    assert score_listing(paid, tech(), today=TODAY).score == score_listing(listing, tech(), today=TODAY).score
    assert not any("pay" in p["why"] for p in score_listing(listing, wants, today=TODAY).parts)
    # (the second review) only a sure pay earns it: one read from the words may be wrong
    unsure = {**paid, "pay_sure": False}
    assert score_listing(unsure, wants, today=TODAY).score == plain.score


HOURLY_LISTING = {"title": "Equipment Technician", "location": "Phoenix, AZ", "posted": "2026-10-01"}


def _paid(lo, hi, period="hour", sure=True):
    return {**HOURLY_LISTING, "pay_min": lo, "pay_max": hi, "pay_period": period, "pay_source": "text",
            "pay_sure": sure}


def _wants(**prefs) -> Profile:
    return tech(preferences={**tech().get("preferences"), **prefs})


def _pay_parts(fit):
    return [p for p in fit.parts if "pay" in p["why"]]


def test_an_hourly_opening_is_compared_with_the_desired_hourly_pay():
    """+5 "pay meets your desired $18 an hour" when an hourly opening's top figure reaches desired_hourly; the yearly
    desired_salary isn't also consulted (one plus at most); never a minus."""
    plain = score_listing(HOURLY_LISTING, _wants(desired_hourly="$18"), today=TODAY)
    met = score_listing(_paid(16, 20), _wants(desired_hourly="$18"), today=TODAY)
    assert met.score == plain.score + 5 and "pay meets your desired $18 an hour" in met.reasons
    assert _pay_parts(met) == [{"why": "pay meets your desired $18 an hour", "points": 5}]
    # exactly at it, and a figure with no most (its least is its top)
    assert _pay_parts(score_listing(_paid(18, None), _wants(desired_hourly=18), today=TODAY))
    # cents are said with two decimals
    said = score_listing(_paid(19, 20), _wants(desired_hourly="18.50"), today=TODAY)
    assert _pay_parts(said) == [{"why": "pay meets your desired $18.50 an hour", "points": 5}]
    # below it: nothing, and not the yearly figure's plus either (28 an hour is about $58,240 a year, over $55,000)
    below = score_listing(_paid(20, 28), _wants(desired_hourly="$30", desired_salary="$55,000"), today=TODAY)
    assert _pay_parts(below) == [] and below.score == score_listing(HOURLY_LISTING, _wants(), today=TODAY).score
    # both set and both met: one plus only, and it's the hourly one
    both = score_listing(_paid(26, 28), _wants(desired_hourly="$18", desired_salary="$55,000"), today=TODAY)
    assert _pay_parts(both) == [{"why": "pay meets your desired $18 an hour", "points": 5}]
    # pay not sure or not listed: nothing
    assert not _pay_parts(score_listing(_paid(16, 20, sure=False), _wants(desired_hourly="$18"), today=TODAY))
    assert not _pay_parts(score_listing(HOURLY_LISTING, _wants(desired_hourly="$18"), today=TODAY))
    # a figure that isn't an hourly rate is no wish
    assert not _pay_parts(score_listing(_paid(16, 20), _wants(desired_hourly="$85,000"), today=TODAY))


def test_an_hourly_opening_without_a_desired_hourly_scores_as_it_did():
    """With only desired_salary, an hourly opening is compared over a year, byte for byte as before."""
    wants = _wants(desired_salary="$55,000")
    met = score_listing(_paid(26, 28), wants, today=TODAY)
    assert _pay_parts(met) == [{"why": "pay meets your desired $55,000", "points": 5}]
    assert met.reasons[-1] == "pay meets your desired $55,000"
    # an unusable desired_hourly is no desired_hourly
    junk = score_listing(_paid(26, 28), _wants(desired_salary="$55,000", desired_hourly="garbage"), today=TODAY)
    assert junk.parts == met.parts and junk.reasons == met.reasons and junk.score == met.score
    # the same profile, a listing paid by the year
    yearly = score_listing(_paid(60000, 70000, "year"), wants, today=TODAY)
    assert _pay_parts(yearly) == [{"why": "pay meets your desired $55,000", "points": 5}]


def test_an_opening_paid_another_way_is_compared_over_a_year_with_the_desired_hourly_alone():
    """No desired_salary but a desired_hourly: a yearly opening is compared at 2,080 hours, and the reason says the
    hourly figure the person gave, never a yearly one."""
    wants = _wants(desired_hourly="$18")  # (18 × 2,080 = $37,440)
    # (2,080 hours and no more: a year topping out at $40,000 meets $18 an hour, and misses $20, which is $41,600)
    assert _pay_parts(score_listing(_paid(35000, 40000, "year"), wants, today=TODAY))
    assert not _pay_parts(score_listing(_paid(35000, 40000, "year"), _wants(desired_hourly="$20"), today=TODAY))
    met = score_listing(_paid(40000, 50000, "year"), wants, today=TODAY)
    assert _pay_parts(met) == [{"why": "pay meets your desired $18 an hour", "points": 5}]
    assert not _pay_parts(score_listing(_paid(30000, 36000, "year"), wants, today=TODAY))
    assert _pay_parts(score_listing(_paid(3500, 4000, "month"), wants, today=TODAY))
    assert not _pay_parts(score_listing(_paid(40000, 50000, "year", sure=False), wants, today=TODAY))
    # with a desired_salary too, the yearly figure is the one compared and said, as before
    both = score_listing(_paid(40000, 50000, "year"), _wants(desired_hourly="$18", desired_salary="$45,000"),
                         today=TODAY)
    assert _pay_parts(both) == [{"why": "pay meets your desired $45,000", "points": 5}]
    below = score_listing(_paid(40000, 50000, "year"), _wants(desired_hourly="$18", desired_salary="$90,000"),
                          today=TODAY)
    assert not _pay_parts(below)


def test_recommend_takes_a_read_postings_pay_onto_the_opening():
    """A read posting's pay goes on its opening (shown on the desk) and in its posting's fields, and is scored."""
    p = tech(preferences={**tech().get("preferences"), "desired_salary": 50000})

    async def search(query, location, limit):
        return {"results": [{"company": "Example Fab", "title": "Equipment Technician", "url": "https://x/paid",
                             "location": "Phoenix, AZ"}]}

    async def fetch(url):
        return Posting(url=url, description=LAM_FSE2, location="Phoenix, AZ", salary="$26 - $28 an hour",
                       pay_min=26, pay_max=28, pay_period="hour", pay_source="text", pay_sure=True)

    item = asyncio.run(recommend(p, search, read_postings=1, fetch=fetch, today=TODAY))["results"][0]
    assert (item["pay_min"], item["pay_max"], item["pay_period"], item["pay_source"]) == (26, 28, "hour", "text")
    assert item["posting"]["pay_period"] == "hour" and item["posting"]["salary"] == "$26 - $28 an hour"
    assert "pay meets your desired $50,000" in item["fit"]["reasons"]


def test_recommend_takes_where_a_read_posting_says_its_done_when_it_says_it_better():
    """The design of Oct 18, F3: the opening keeps where the list said it's done, unless the posting read says it from
    a better source (its own field over the location's words over its sentences)."""
    async def search(query, location, limit):
        return {"results": [
            {"company": "Example Fab", "title": "Equipment Technician", "url": "https://x/field",
             "location": "Remote - US", "workplace": "remote", "workplace_source": "location"},
            {"company": "Example Fab", "title": "Equipment Technician", "url": "https://x/text",
             "location": "Remote - US", "workplace": "remote", "workplace_source": "location"}]}

    async def fetch(url):
        said = ("hybrid", "structured") if url.endswith("field") else ("onsite", "text")
        return Posting(url=url, description=LAM_FSE2, location="Phoenix, AZ", workplace=said[0],
                       workplace_source=said[1])

    items = {i["url"]: i for i in asyncio.run(recommend(tech(), search, read_postings=2, fetch=fetch,
                                                        today=TODAY))["results"]}
    assert (items["https://x/field"]["workplace"], items["https://x/field"]["workplace_source"]) == \
        ("hybrid", "structured")
    assert (items["https://x/text"]["workplace"], items["https://x/text"]["workplace_source"]) == ("remote", "location")
    assert items["https://x/text"]["posting"]["workplace"] == "onsite"  # (the posting's own, kept with it)


# ------------------------------------------------------------------ the filter row's facts (the design of Oct 18, F5)


@pytest.mark.parametrize("title, level", [
    ("Field Service Engineer Intern", "intern"), ("Co-op, Equipment Engineering", "intern"),
    ("Senior Equipment Technician", "senior"), ("Sr. Field Service Engineer", "senior"),
    ("Lead Process Technician", "senior"), ("Maintenance Supervisor", "senior"), ("Technician III", "senior"),
    ("Technician II", "mid"), ("Technician I", "entry"), ("Field Service Technician I-III", "entry"),
    ("Entry Level Equipment Technician", "entry"), ("Junior Analyst", "entry"), ("Equipment Technician", ""),
])
def test_a_titles_level_is_read_by_the_scores_own_rules(title, level):
    from job_apply.recommend import title_rank

    assert title_rank(title) == level
    assert score_listing({"title": title}, tech(), today=TODAY).to_dict()["facts"] == {"level": level}


@pytest.mark.parametrize("text, travel", [
    ("Must be willing to travel up to 75% of the time.", 75), ("Travel: 0-25%", 25), ("Up to 10% travel.", 10),
    ("Travel required: up to 50%", 50), ("Domestic and international travel up to 40% expected.", 40),
    ("20% domestic travel", 20), ("Travel Percentage: 25%", 25), ("Travel - Up to 30% of the time", 30),
    # not the job's travel: its benefits
    ("We pay travel reimbursement; 401(k) with 100% match.", None),
    ("This role is eligible for 100% travel reimbursement.", None),
    ("We cover 100% of travel costs.", None), ("Some travel may be required.", None),
])
def test_travel_is_said_as_the_jobs_share_of_its_time(text, travel):
    from job_apply.recommend import travel_said

    assert travel_said(text) == travel


@pytest.mark.parametrize("text, said", [
    ("Shift: 1st Shift (United States of America)", ("day", True)),
    ("Shift: 3rd Shift (United States of America)", ("other", True)),
    ("Shift: Nights", ("other", True)), ("Schedule: Days/Nights", ("mixed", True)),
    ("Hours: 6pm - 6am, nights", ("", False)), ("Schedule: Full Time", ("", False)),  # (not "Hours:": the review)
    ("Work Schedule: Monday - Friday", ("", False)),
    # its sentences: shown, never sure (it may be a "no")
    ("This is a day shift role.", ("day", False)), ("We have no night shifts.", ("", False)),
    ("Equipment Technician. Grow your insights.", ("", False)),
])
def test_a_shift_is_sure_only_from_the_postings_own_shift_line(text, said):
    from job_apply.recommend import shift_said

    assert shift_said(text) == said


def test_a_read_postings_requirements_are_its_facts_and_an_unread_one_says_none():
    """The design of Oct 18, F5: the fit carries what the desk's filter chips hide by, the posting's requirements once
    read (the same reading that blocks a job's recommendation) and its title's level always."""
    text = ("Equipment Technician\nMinimum Qualifications:\n- Bachelor's degree in Electrical Engineering required.\n"
            "- Active Secret clearance required.\n- Up to 50% travel.\nShift: Nights\n"
            "Preferred Qualifications:\n- Master's degree preferred.")
    facts = score_listing({"title": "Senior Equipment Technician"}, tech(), text, TODAY).to_dict()["facts"]
    # (a degree and a clearance in its requirements' sentences: shown, never sure, the second review of the filters;
    # only a line labelled with them is)
    assert facts == {"level": "senior", "read": True, "degree": "bachelor", "degree_or_equivalent": False,
                     "degree_sure": False, "clearance": True, "clearance_later": False, "clearance_sure": False,
                     "travel": 50, "travel_sure": True, "shift": "other", "shift_sure": True,
                     "no_sponsorship": False}
    labelled = text + "\nRequired Education: Bachelor's Degree\nClearance Type: Secret"
    facts = score_listing({"title": "Equipment Technician"}, tech(), labelled, TODAY).to_dict()["facts"]
    assert (facts["degree"], facts["degree_sure"], facts["clearance"], facts["clearance_sure"]) == \
        ("bachelor", True, True, True)
    later = ("Requirements:\n- Associate's degree or equivalent experience.\n- Ability to obtain a Secret clearance.\n"
             "Travel to customer sites; travel reimbursement and a 401(k) with 100% match.")
    facts = score_listing({"title": "Equipment Technician"}, tech(), later, TODAY).to_dict()["facts"]
    assert (facts["degree"], facts["degree_or_equivalent"], facts["clearance"], facts["clearance_later"]) == \
        ("associate", True, False, True)
    assert (facts["travel"], facts["travel_sure"]) == (100, False)  # (requirements' wider reading: never hides)
    assert (facts["shift"], facts["shift_sure"]) == ("", False)
    assert score_listing({"title": "Equipment Technician"}, tech(), today=TODAY).to_dict()["facts"] == {"level": ""}


# ------------------------------------------------------------------ titles to leave out (the design of Oct 18, F4)


def test_a_title_to_leave_out_is_matched_as_whole_words_and_never_recommended():
    """preferences.avoid_titles: an opening whose title has one of them as whole words, any case, is left out with a
    concern (shown under All, never recommended); "Senior" is never found inside "Seniority", nor "Lead" in "Leader"."""
    from job_apply.recommend import avoided_title

    avoid = ["Senior", "call center", "Lead"]
    assert avoided_title("Senior Equipment Technician", avoid) == "Senior"
    assert avoided_title("SENIOR FIELD SERVICE ENGINEER", avoid) == "Senior"
    assert avoided_title("Sr. Technician, Senior-Level", avoid) == "Senior"
    assert avoided_title("Call Center Agent - Equipment Support", avoid) == "call center"
    assert avoided_title("Equipment Technician (Lead)", avoid) == "Lead"
    for kept in ("Seniority Records Clerk", "Equipment Technician", "Team Leader, Equipment", "Callcenter Analyst",
                 "Call Centre Agent", "Center for Call Quality"):
        assert avoided_title(kept, avoid) is None, kept
    assert avoided_title("Senior Technician", []) is None

    wants = tech(preferences={**tech().get("preferences"), "avoid_titles": ["Senior", " senior ", "Call  Center", ""]})
    assert wants.avoid_titles == ["Senior", "Call Center"]  # (each once, as written)
    assert tech(preferences={"avoid_titles": "Senior"}).avoid_titles == ["Senior"]  # (one written bare)
    # (the review of F4) several written as one, by hand: each of them
    assert tech(preferences={"avoid_titles": "Senior, Call Center; Night | senior"}).avoid_titles == \
        ["Senior", "Call Center", "Night"]
    assert tech(preferences={"avoid_titles": ["Lead, Principal"]}).avoid_titles == ["Lead", "Principal"]
    listing = {"title": "Senior Equipment Technician", "location": "Phoenix, AZ", "posted": "2026-10-01"}
    plain = score_listing(listing, tech(), today=TODAY)
    left = score_listing(listing, wants, today=TODAY)
    assert left.avoided == "Senior" and not left.recommended and left.score == plain.score - 25
    assert not left.blocked and left.to_dict()["avoided"] == "Senior"  # (no requirement unmet: a title left out)
    assert "title has “Senior”, which you leave out" in left.concerns
    assert {"why": "title has “Senior”, which you leave out", "points": -25} in left.parts
    fine = score_listing({**listing, "title": "Seniority Equipment Technician"}, wants, today=TODAY)
    assert not fine.avoided and not any("leave out" in c for c in fine.concerns)


def test_a_title_to_leave_out_folds_accents_and_reads_a_short_word_as_the_whole():
    """The review of F4: accents folded on both sides ("Técnico" is "Tecnico"), and "Sr", "Jr" and "Mgr" the same
    words as "Senior", "Junior" and "Manager", both ways; never inside a word still. Only for titles to leave out: the
    answer rules' norm() is as it was."""
    from job_apply.autofill import norm
    from job_apply.recommend import avoided_title

    assert avoided_title("Técnico de Campo", ["Tecnico"]) == "Tecnico"
    assert avoided_title("Tecnico de Campo", ["Técnico"]) == "Técnico"
    assert avoided_title("Café Attendant", ["cafe"]) == "cafe"
    assert avoided_title("Sr. Field Service Technician", ["Senior"]) == "Senior"
    assert avoided_title("Senior Field Service Technician", ["Sr"]) == "Sr"
    assert avoided_title("Sr Technician", ["Sr."]) == "Sr."
    assert avoided_title("Jr. Accountant", ["Junior"]) == "Junior"
    assert avoided_title("Junior Accountant", ["jr"]) == "jr"
    assert avoided_title("Operations Mgr", ["Manager"]) == "Manager"
    assert avoided_title("Manager, Operations", ["Mgr"]) == "Mgr"
    for kept, avoid in (("Seniority Clerk", "Sr"), ("Srinivasan Fellowship Technician", "Senior"),
                        ("Mgrs Assistant", "Manager"), ("Técnico de Campo", "Tec")):
        assert avoided_title(kept, [avoid]) is None, (kept, avoid)
    assert norm("Técnico") == "t cnico"  # (unchanged for the answer rules)


# ------------------------------------------------------------------ sponsorship offered (the design of Oct 18, F7)

# a made-up posting (no fixture says it yet), its second requirement the employer's word on sponsorship
WONT_SPONSOR = ("Equipment Technician\nMinimum Qualifications:\n- Associate's degree in electronics.\n"
                "- Must be authorized to work in the U.S. without sponsorship, now or in the future.\n"
                "Benefits: medical, dental, 401(k).")


def test_a_posting_that_wont_sponsor_blocks_only_a_person_who_needs_sponsorship():
    """requirements()["no_sponsorship"], read from the posting's plain words: -30 and blocked (shown, never
    recommended) only for a profile whose work_authorization.requires_sponsorship is true; for anyone else it's
    information only (the fit's facts), with no point taken."""
    assert requirements(WONT_SPONSOR)["no_sponsorship"] is True
    open_text = WONT_SPONSOR.replace("without sponsorship", "with or without sponsorship")
    assert requirements(open_text)["no_sponsorship"] is False
    listing = {"title": "Equipment Technician", "location": "Phoenix, AZ", "posted": "2026-10-01"}
    needs = tech(work_authorization={"us_person": True, "requires_sponsorship": True})
    blocked = score_listing(listing, needs, WONT_SPONSOR, TODAY)
    open_to = score_listing(listing, needs, open_text, TODAY)
    assert blocked.blocked and not blocked.recommended and blocked.score == open_to.score - 30
    assert "says it won't sponsor a work visa (your profile says you need sponsorship)" in blocked.concerns
    assert {"why": "says it won't sponsor a work visa", "points": -30} in blocked.parts
    assert blocked.facts["no_sponsorship"] is True and open_to.facts["no_sponsorship"] is False
    for who in (tech(), tech(work_authorization={"us_person": True, "requires_sponsorship": False})):
        fit = score_listing(listing, who, WONT_SPONSOR, TODAY)
        assert not fit.blocked and fit.recommended and fit.facts["no_sponsorship"] is True
        assert not any("sponsor" in p["why"] for p in fit.parts) and not any("sponsor" in c for c in fit.concerns)


# ------------------------------------------------------------- kinds of hourly work (data/job_kinds.yaml)


def _kinds_file(monkeypatch, tmp_path, text):
    from job_apply import config

    path = tmp_path / "job_kinds.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "JOB_KINDS", path)


def test_job_kinds_are_the_ten_shipped():
    from job_apply.config import job_kinds

    kinds = job_kinds()
    assert [k["id"] for k in kinds] == ["store", "grocery", "food", "warehouse", "hotel", "cleaning", "security",
                                        "customer_service", "care", "office"]
    store = kinds[0]
    assert store["label"] == "Store and cashier" and store["titles"][0] == "Cashier" and len(store["titles"]) == 10
    assert store["also"] == {"Stocker": ["Stocking", "Stock"], "Merchandiser": ["Merchandising"],
                             "Sales Associate": ["Retail Sales"],
                             "Store Associate": ["Merchandise Associate", "Retail Merchandise Associate"],
                             "Cashier": ["Front End Entry Level", "Front End Team Member",
                                         "Front End Checkout Team Associate", "Guest Advocate"],
                             "Personal Shopper": ["In-Store Shopper"]}


@pytest.mark.parametrize("text, ids", [
    ("- just\n- a list\n", []),
    ("kinds: nope\n", []),
    ("kinds: [1, 2]\n", []),
    (": : :\n\t[", []),
    ("kinds:\n  - {id: a, label: A}\n  - {id: b, label: B, titles: []}\n  - {id: c, label: C, titles: [x, 3]}\n", []),
    ("kinds:\n  - {id: has space, label: A, titles: [x]}\n  - {id: Upper, label: A, titles: [x]}\n"
     "  - {id: ok_one, label: Fine, titles: [Cashier]}\n  - {id: noLabel, titles: [x]}\n", ["ok_one"]),
])
def test_a_malformed_kinds_file_gives_the_valid_entries_only(monkeypatch, tmp_path, text, ids):
    from job_apply.config import job_kinds

    _kinds_file(monkeypatch, tmp_path, text)
    assert [k["id"] for k in job_kinds()] == ids


def test_a_missing_kinds_file_gives_none(monkeypatch, tmp_path):
    from job_apply import config
    from job_apply.config import job_kinds

    monkeypatch.setattr(config, "JOB_KINDS", tmp_path / "nothing.yaml")
    assert job_kinds() == []


def test_chosen_kinds_add_their_titles_after_the_persons_own():
    from job_apply.recommend import target_titles

    own = ["Field Service Engineer", "cashier"]
    base = target_titles(tech())
    assert base == ["Field Service Engineer", "Equipment Technician"]
    got = target_titles(tech(preferences={"titles": own, "job_kinds": ["store"]}))
    assert got[:2] == own and got[2:] == ["Sales Associate", "Store Associate", "Stocker", "Team Member",
                                          "Customer Service Associate", "Merchandiser", "Personal Shopper",
                                          "Donation Attendant", "Member Specialist"]
    both = target_titles(tech(preferences={"titles": own, "job_kinds": ["warehouse", "store"]}))
    assert both[:2] == own and len({t.casefold() for t in both}) == len(both)
    assert set(both[2:]) == set(got[2:]) | {"Warehouse Associate", "Package Handler", "Picker", "Packer",
                                            "Material Handler", "Loader", "Driver Helper", "Delivery Driver",
                                            "Warehouse Worker", "Merchandise Processor"}


def test_the_titles_searched_take_one_of_each_chosen_kind_in_turn():
    """Only the first few titles are sent to an employer's search (MAX_ALTERNATIVES): with two kinds chosen they
    are two of each, in the order the person named the kinds, never the first kind in the file alone (the review of
    0.4.41). A title two kinds share ("Team Member") is there once."""
    from job_apply.recommend import target_titles

    prof = tech(preferences={"job_kinds": ["food", "store"]})
    titles = target_titles(prof)
    assert titles[:4] == ["Crew Member", "Cashier", "Team Member", "Sales Associate"], titles
    assert alternatives(target_query(prof)) == titles[:4]  # (the query carries them all; a search sends four)
    assert target_query(prof) == " | ".join(titles)
    assert titles.count("Team Member") == 1 and len({t.casefold() for t in titles}) == len(titles) == 23
    assert alternatives(target_query(tech(preferences={"job_kinds": ["store", "food"]}))) == [
        "Cashier", "Crew Member", "Sales Associate", "Team Member"]
    # a person's own titles stay first, and fill the search before any kind's
    own = ["A One", "B Two", "C Three", "D Four"]
    assert alternatives(target_query(tech(preferences={"titles": own, "job_kinds": ["food"]}))) == own


def test_the_query_carries_every_title_and_a_search_still_sends_four():
    """An hourly employer is asked once and its openings kept by all the person's titles (search.title_in_query), so
    the query holds all seven; alternatives() still gives an ordinary employer the first four."""
    own = [f"Title {n}" for n in range(1, 8)]
    query = target_query(tech(preferences={"titles": own}))
    assert query == " | ".join(own)
    assert all_alternatives(query) == own and alternatives(query) == own[:4]


@pytest.mark.parametrize("chosen", [["STORE"], [" store "], "store", "Store", ["store", "store"], ["nope", "store"]])
def test_a_kind_is_read_as_a_person_writes_it(chosen):
    """A kind's id in capitals, with spaces around it, or as a lone value (as `titles: Cashier` is read) is that
    kind, not silently none (the review of 0.4.41)."""
    from job_apply.recommend import target_titles

    assert target_titles(tech(preferences={"job_kinds": chosen})) == [
        "Cashier", "Sales Associate", "Store Associate", "Stocker", "Team Member", "Customer Service Associate",
        "Merchandiser", "Personal Shopper", "Donation Attendant", "Member Specialist"]


@pytest.mark.parametrize("chosen", ["customer service", "Customer Service", ["customer-service"],
                                    [" Customer  Service "]])
def test_a_kind_of_two_words_is_read_with_a_space_or_a_dash(chosen):
    from job_apply.recommend import target_titles

    assert target_titles(tech(preferences={"job_kinds": chosen})) == [
        "Customer Service Representative", "Call Center Representative"]


@pytest.mark.parametrize("chosen", [["nope"], {"store": 1}, 5, [], None, "", [3, None, ["store"]], True])
def test_unknown_or_wrong_job_kinds_change_nothing(chosen):
    from job_apply.recommend import target_titles

    prefs = {"titles": ["Field Service Engineer"], "job_kinds": chosen}
    assert target_titles(tech(preferences=prefs)) == ["Field Service Engineer"]
    from job_apply.search import DEFAULT_TITLES
    assert target_titles(tech(preferences={"job_kinds": chosen})) == list(DEFAULT_TITLES)  # (as today)


def test_the_kinds_file_keeps_one_of_a_repeated_id_and_title_and_hands_out_copies(monkeypatch, tmp_path):
    from job_apply.config import job_kinds

    _kinds_file(monkeypatch, tmp_path, "kinds:\n  - {id: a, label: First, titles: [Xy, xy, ' XY ', Y]}\n"
                                       "  - {id: a, label: Second, titles: [Z]}\n  - {id: b, label: B, titles: [Z]}\n")
    kept = [{"id": "a", "label": "First", "titles": ["Xy", "Y"], "also": {}},  # (the first way a title is written)
            {"id": "b", "label": "B", "titles": ["Z"], "also": {}}]
    assert job_kinds() == kept
    got = job_kinds()
    got[0]["titles"].append("mine")
    got[0]["label"] = "changed"
    got.pop()
    assert job_kinds() == kept


def test_a_kinds_other_ways_of_writing_a_title_are_read_and_a_wrong_one_left_out(monkeypatch, tmp_path):
    """`also` names other ways a posting writes one of the kind's titles ("Janitorial" for Janitor): text, under a
    title the kind has; anything else there is left out and the kind kept."""
    from job_apply.config import job_kinds
    from job_apply.search import target_hit

    _kinds_file(monkeypatch, tmp_path, "kinds:\n  - id: a\n    label: A\n    titles: [Janitor, Host]\n"
                                       "    also: {Janitor: [Janitorial, 3, ''], host: Hostess, Nobody: [X], 5: [Y],"
                                       " HOST: [Hostess, Hosts]}\n"
                                       "  - {id: b, label: B, titles: [Cook], also: [not, a, mapping]}\n")
    kinds = job_kinds()
    assert kinds == [{"id": "a", "label": "A", "titles": ["Janitor", "Host"],
                      "also": {"Janitor": ["Janitorial"], "Host": ["Hostess", "Hosts"]}},
                     {"id": "b", "label": "B", "titles": ["Cook"], "also": {}}]
    kinds[0]["also"]["Janitor"].append("mine")
    assert job_kinds()[0]["also"]["Janitor"] == ["Janitorial"]
    strict = {"cook", "janitor", "host"}
    assert target_hit("Janitorial Associate", ["Cook", "Janitor"], strict) == "Janitor"
    assert target_hit("Hostess", ["host"], strict) == "host" and target_hit("Hostess", ["Cook"], strict) is None
    assert target_hit("Hosting Engineer", ["Host"], strict) is None
    assert target_hit("Hosting Engineer", ["Host"]) == "Host"  # (a title of the person's own: as always)


def _kind_fit(kinds, title, **prefs):
    """A posting in the person's own town, posted this week, scored for a person who chose these kinds."""
    prof = tech(preferences={"job_kinds": kinds, "locations": ["Phoenix, AZ"], **prefs},
                work_history=[{"title": "Cashier", "company": "Example Market", "start": "2022-01", "end": "present"}])
    return score_listing({"title": title, "location": "Phoenix, AZ", "posted": "2026-10-03"}, prof, today=TODAY)


@pytest.mark.parametrize("kind, title", [
    ("store", "Lead Cashier"), ("store", "Customer Service Manager"), ("store", "Retail Sales Manager"),
    ("store", "Retail Sales Representative"),
    ("store", "Merchandise Associate Manager"), ("store", "Front End Developer"),
    ("store", "Front End Entry Level Engineer"), ("store", "Real Estate Retail Sales"),
    ("food", "Windows Server Administrator"), ("food", "SQL Server Developer"), ("food", "Server Administrator"),
    ("food", "Server Hardware Validation Engineer"), ("food", "Data Center Server Technician"),
    ("food", "Server Technician"), ("food", "Server Build Technician"), ("food", "Server Operations Technician"),
    ("food", "Server Support Specialist"), ("food", "Mail Server Specialist"), ("food", "Server Admin"),
    ("food", "Web Hosting Engineer"), ("food", "Hosting Support Specialist"), ("food", "Host Integration Engineer"),
    ("food", "Podcast Host"), ("food", "TV Host"), ("food", "Host Relations Specialist"),
    ("food", "Cookie Decorator"), ("food", "Cook County Analyst"), ("food", "Cook Medical Sales Representative"),
    ("food", "Food Scientist"), ("food", "Financial Services Representative"), ("food", "Engineer - Server Team"),
    ("hotel", "Data Steward"), ("hotel", "Clinical Data Steward"), ("hotel", "Stewardship Coordinator"),
    ("hotel", "Front End Developer"), ("hotel", "Service Desk Analyst"), ("hotel", "Executive Housekeeper"),
    ("security", "Information Security Officer"), ("security", "Cyber Security Officer"),
    ("security", "Network Security Officer"), ("security", "Chief Information Security Officer"),
    ("security", "Principal Security Officer"), ("security", "Cloud Security Architect"),
    ("security", "Security Engineer"), ("security", "IT Security Officer"), ("security", "Data Security Officer"),
    ("security", "Security Officer Program Specialist"), ("security", "Security Officer Consultant"),
    ("security", "Security Sales Representative"),
    ("cleaning", "Environmental Services Engineer"), ("cleaning", "Porter Novelli Account Executive"),
    ("cleaning", "Custodian of Records"), ("cleaning", "Records Custodian"), ("cleaning", "Evidence Custodian"),
    ("cleaning", "Environmental Compliance Specialist"), ("cleaning", "Janitorial Services Manager"),
    ("warehouse", "Loader Engineer"), ("warehouse", "Packer Engineer"), ("warehouse", "Driver Developer"),
    ("warehouse", "Software Engineer, Delivery"), ("warehouse", "Packaging Engineer"),
    ("warehouse", "Materials Scientist"), ("warehouse", "Cherry Picker Operator"),
    ("office", "Office Assistant Professor"), ("office", "Data Engineer"), ("office", "Data Scientist"),
    ("office", "Data Steward"),
    ("store", "Team Member Relations Manager"), ("store", "Real Estate Sales Associate"),
    ("store", "Insurance Sales Associate"), ("store", "Stock Plan Administrator"), ("store", "Merchandising Analyst"),
    ("care", "Patient Care Nurse"), ("care", "Registered Nurse (RN)"), ("care", "Pharmacy Technician"),
    ("care", "Server Technician"),
    ("security", "Facility Security Officer (FSO)"), ("security", "Security Compliance Officer"),
    ("store", "Mortgage Sales Associate"), ("store", "Inside Sales Associate"), ("store", "Enterprise Sales Associate"),
    ("cleaning", "Fund Custodian"), ("food", "Talk Show Host"), ("hotel", "Product Steward"),
    ("warehouse", "Packer Maintenance Mechanic"), ("warehouse", "Delivery Driver Recruiter"),
    ("warehouse", "Loader Operator"), ("security", "Security Guard Card Instructor"),
    ("food", "Host Home Provider"), ("office", "Receptionist Software Trainer"),
    ("office", "Administrative Assistant to the Director"),
    ("warehouse", "Packer Truck Driver"), ("warehouse", "Loader Driver - Solid Waste"),  # a city's refuse trucks
])
def test_a_kind_of_hourly_work_never_counts_for_other_work(kind, title):
    """A kind's title is the desk's word, not the person's: "Server" for a restaurant's is no reason to recommend a
    "Windows Server Administrator" or a "Server Technician", nor "Security Officer" a "Chief Information Security
    Officer" (the reviews of 0.4.41: these scored 70 to 90 and were recommended). Such a title counts only where the
    posting is that job; it is never "near" one."""
    fit = _kind_fit([kind], title)
    assert not any(r.startswith("title matches") for r in fit.reasons), fit.reasons
    assert "not one of your target titles" in fit.concerns and not fit.recommended, (fit.score, fit.parts)


@pytest.mark.parametrize("kind, title, hit", [
    ("store", "Part-Time Cashier Associate", "Cashier"), ("store", "Cashiers", "Cashier"),
    ("store", "Retail Sales Associate - Seasonal", "Sales Associate"),
    ("store", "Sales Floor Associate", "Sales Associate"), ("store", "Cashier/Stocker", "Cashier"),
    ("store", "Senior Cashier", "Cashier"), ("store", "Overnight Stocker", "Stocker"),
    ("store", "Cashier (Part Time) - #221", "Cashier"), ("store", "Cashier Team Member", "Cashier"),
    ("store", "Team Member - Store #1234", "Team Member"), ("store", "Stocking Associate", "Stocker"),
    ("store", "Stock Clerk", "Stocker"), ("store", "Merchandising Associate", "Merchandiser"),
    ("food", "Server - Breakfast", "Server"), ("food", "Servers and Hosts", "Host"), ("food", "Line Cook II", "Cook"),
    ("food", "Flight Crew Member", "Crew Member"), ("food", "Barista (Part Time)", "Barista"),
    ("food", "Server/Bartender", "Server"), ("food", "Banquet Server", "Server"), ("food", "Hostess", "Host"),
    ("food", "Hostess - Banquet", "Host"), ("food", "Server - Executive Dining Room", "Server"),
    ("food", "Line Cook - Cloud Kitchen", "Cook"), ("food", "Dish Washer", "Dishwasher"),
    ("store", "Retail Sales \u2013 Part Time", "Sales Associate"),  # (Lowe's, Safeway: Dec 2026, 28 near Phoenix)
    ("store", "Retail Sales and Store Support", "Sales Associate"),
    ("store", "Retail Merchandise Associate", "Store Associate"),  # (TJX's: 19 near Phoenix)
    ("store", "merchandise associate", "Store Associate"),
    ("store", "Guest Advocate (Cashier or Front of Store Attendant/Cart Attendant)", "Cashier"),
    ("store", "Front End Entry Level", "Cashier"), ("store", "Food City Front End Team Member - 48th St", "Cashier"),
    ("store", "Customer Service Associate I", "Customer Service Associate"),  # (Family Dollar's, Dollar Tree's)
    ("food", "Broista - Flagstaff, AZ", "Barista"),  # (Dutch Bros' word for it: the live check, Dec 2026)
    ("hotel", "Housekeeper", "Housekeeper"), ("hotel", "Kitchen Steward", "Steward"),
    ("hotel", "Cage Cashier", "Cage Cashier"), ("hotel", "Housekeeping Aide", "Housekeeper"),
    ("security", "Security Officer - Overnight", "Security Officer"),
    ("security", "Unarmed Security Guard", "Security Guard"),
    ("security", "Security Officer - Data Center", "Security Officer"),
    ("security", "Data Center Security Officer", "Security Officer"),
    ("security", "Data Center Security Guard", "Security Guard"),
    ("security", "Security Officer (IT Building)", "Security Officer"),
    ("security", "Security Officer - Information Desk", "Security Officer"),
    ("cleaning", "Environmental Services Aide", "Environmental Services"), ("cleaning", "Lot Porter", "Porter"),
    ("cleaning", "Janitorial Associate", "Janitor"), ("cleaning", "Custodial Worker", "Custodian"),
    ("cleaning", "Janitor - Data Center", "Janitor"), ("cleaning", "Custodian - Engineering Building", "Custodian"),
    ("cleaning", "Environmental Services Technician", "Environmental Services Technician"),
    ("warehouse", "Warehouse Associate I", "Warehouse Associate"), ("warehouse", "Picker & Packer", "Picker"),
    ("warehouse", "Picker - Windows and Doors", "Picker"),
    ("warehouse", "Hazardous Materials Handler", "Material Handler"),
    ("warehouse", "Warehouse Worker", "Warehouse Worker"),
    ("care", "Environmental Services Technician", "Environmental Services Technician"),
    ("care", "Dietary Aide", "Dietary Aide"), ("care", "Patient Transporter (RN)", "Patient Transporter"),
    ("care", "Caregiver - Nurse Assistant", "Caregiver"),
    ("office", "Data Entry Clerk II", "Data Entry Clerk"), ("office", "Front Office Receptionist", "Receptionist"),
    ("office", "Medical Receptionist", "Receptionist"), ("office", "Receptionist - Engineering Firm", "Receptionist"),
    ("office", "Office Admin Assistant", "Office Assistant"),
    ("customer_service", "Customer Service Representative I", "Customer Service Representative"),
    ("customer_service", "Customer Service Rep", "Customer Service Representative"),
    ("customer_service", "Customer Service Representative - Information Desk", "Customer Service Representative"),
    ("customer_service", "Customer Service Reps", "Customer Service Representative"),
    # whatever else follows the title, short of another job's word: a kind of place, a town, pay, "needed"
    ("security", "Security Officer Unarmed", "Security Officer"),
    ("security", "Security Guard Unarmed - Weekends", "Security Guard"),
    ("warehouse", "Delivery Driver CDL", "Delivery Driver"), ("care", "Caregiver PRN", "Caregiver"),
    ("care", "Caregivers Needed - Weekly Pay", "Caregiver"), ("store", "Cashier Needed", "Cashier"),
    ("store", "Cashier Phoenix AZ", "Cashier"), ("food", "Server Fine Dining", "Server"),
    ("warehouse", "Warehouse Associate $19.50 per hour", "Warehouse Associate"),
    ("store", "Cashier|Store 1234", "Cashier"), ("food", "Server\u2014Banquets", "Server"),
    ("cleaning", "EVS Aide", "Environmental Services"),
    ("cleaning", "EVS Technician", "Environmental Services Technician"),
    ("care", "Environmental Services Tech II", "Environmental Services Technician"),
    ("care", "Dietary Aid", "Dietary Aide"), ("office", "Admin Assistant", "Administrative Assistant"),
    ("office", "Data Entry Specialist", "Data Entry Specialist"),
    ("office", "Data Entry - Remote", "Data Entry Clerk"),
    # a driver's word that leaves the job what it is: a forklift's, and a licence the job asks for (the review of
    # 0.4.54, whose first cut of the refuse-truck rule dropped these)
    ("warehouse", "Material Handler Forklift Driver", "Material Handler"),
    ("warehouse", "Warehouse Associate Forklift Driver", "Warehouse Associate"),
    ("warehouse", "Loader Fork Lift Driver", "Loader"),
    ("care", "Caregiver with Driver's License", "Caregiver"),
    ("care", "In-Home Caregiver with Valid Driver License", "Caregiver"),
])
def test_a_kinds_title_still_matches_its_own_postings(kind, title, hit):
    """The job itself, however the posting dresses it: part time, a level, a shift, a store's number, a second job
    after a slash, and whatever follows a dash or stands in brackets (where the work is, never what it is: a data
    center's security officer is a security officer). Another way of writing the title counts as the title (the
    file's `also`: "Janitorial" for Janitor, "Hostess" for Host)."""
    fit = _kind_fit([kind], title)
    assert f"title matches “{hit}”" in fit.reasons, (fit.reasons, fit.parts)
    assert "not one of your target titles" not in fit.concerns


def test_a_kinds_title_is_never_near_a_posting():
    """"Near one of yours" is for the titles a person wrote: a kind's title either is the posting's job or isn't
    (the second review of 0.4.41: "technician" made every technician's job near a hospital's, "security" every
    security consultant's)."""
    for kind, title in [("security", "Security Specialist"), ("care", "HVAC Technician"),
                        ("cleaning", "Environmental Specialist"), ("office", "Data Clerk")]:
        fit = _kind_fit([kind], title)
        assert "not one of your target titles" in fit.concerns, (title, fit.parts)
        assert not any(p["why"] == "title near one of yours" for p in fit.parts), title
    # beside a title of the person's own, theirs is still near what it always was
    mine = _kind_fit(["security"], "Recruiting Coordinator", titles=["Recruiter"])
    assert any(p["why"] == "title near one of yours" for p in mine.parts), mine.parts


def test_a_title_of_the_persons_own_is_matched_as_it_always_was_even_one_a_kind_names():
    """The stricter reading is for the titles the desk adds for a kind. A title in the person's own list, typed or
    added from the window's ideas, is theirs and counts as it always has: the start of a word, and near what shares
    a word with it (the third review of 0.4.41: people who had typed "Administrative Assistant" or "Security Guard"
    lost matches and every "near")."""
    own = _kind_fit([], "Executive Administrative Assistant", titles=["Administrative Assistant"])
    assert "title matches “Administrative Assistant”" in own.reasons
    near = _kind_fit([], "Security Officer", titles=["Security Guard"])
    assert any(p["why"] == "title near one of yours" for p in near.parts), near.parts
    assert "title matches “Server”" in _kind_fit([], "SQL Server Developer", titles=["Server"]).reasons
    # and beside a kind that names the same title: the person's own way of matching it wins
    both = _kind_fit(["security"], "Security Officer", titles=["security guard"])
    assert any(p["why"] == "title near one of yours" for p in both.parts) or any(
        r.startswith("title matches") for r in both.reasons), both.parts
    assert "title matches “security guard”" in _kind_fit(["security"], "Security Guards Wanted",
                                                         titles=["security guard"]).reasons


def test_a_kind_makes_its_titles_a_title_match():
    listing = {"title": "Cashier", "location": "Phoenix, AZ"}
    own = {"titles": ["Field Service Engineer"], "locations": ["Phoenix, AZ"]}
    without = score_listing(listing, tech(preferences=own), today=TODAY)
    chosen = score_listing(listing, tech(preferences={"job_kinds": ["store"], "locations": ["Phoenix, AZ"]}),
                           today=TODAY)
    assert "title matches “Cashier”" in chosen.reasons
    assert "not one of your target titles" not in chosen.concerns
    assert "title matches “Cashier”" not in without.reasons


# ------------------------------------------------- minimum age, full or part time, overnight (ranking only)

def _fit(title="Equipment Technician", description="", prof=None, **listing):
    return score_listing({"title": title, "location": "Phoenix, AZ", **listing}, prof or tech(), description, TODAY)


@pytest.mark.parametrize("text,age", [
    ("You must be 18 years of age or older.", 18),
    ("Applicants must be at least 21.", 21),
    ("21+ only", 21),
    ("Candidates must be at least eighteen (18) years old.", 18),
    ("Minimum age: 18", 18),
    ("Must be 21 to serve alcohol.", 21),
    ("Must be 18 and over to apply.", 18),
    ("Must be 18 or older. Must be 21 to serve alcohol.", 21),
    ("18 months of retail work", None),
    ("Must have 18 years of experience.", None),
    ("At least 18 or more hours a week.", None),
    ("Ages 18-24 demographic.", None),
    ("We sell alcohol to customers 21 and over.", None),
    ("Under 18 must have a work permit.", None),
    ("Must be 18 months into the program.", None),
    ("Must be able to lift at least 21 pounds.", None),
    ("Reach shelves at least 18 inches overhead.", None),
    ("A minimum of 18 credit hours in accounting.", None),
    ("Minimum of 21 units completed.", None),
    ("At least 18 years of age.", 18),
    ("You are at least 21 years old.", 21),
    ("Minimum of 18 years of age.", 18),
    ("Must be at least 18 to apply.", 18),
    # an age a younger person may also be, with a permit: not 18 and older
    ("Must be 18 years old (16 with a work permit).", None),
    ("Must be 18 years of age or 16 with a valid work permit.", None),
    ("Must be 18 or older, or 16-17 with a work permit.", None),
    ("Must be 18 or older. Applicants 16 and older may work as baggers.", None),
    ("Must be 21 to serve alcohol; 16 years or older for other jobs.", 21),
    ("Must be 18 or older. Pay starts at $16 an hour for 16 hours a week.", 18),
    # who may join the savings plan, not who may apply
    ("Employees who are 21 years of age or older are eligible to participate in the 401(k).", None),
    ("Employees 18 and older are eligible to enroll in the 401(k) plan.", None),
    ("Must be 18 or older to be eligible for employment.", 18),
    # the people served
    ("Must be comfortable serving members 21 and over.", None),
    ("Candidates must enjoy working with residents 21 and over.", None),
    ("Must check the ID of customers 21 and over.", None),
    ("We love our customers. Must be 21 or older.", 21),
    # as requirement lists say it
    ("Requirements:\n- 18 years of age or older\n- Reliable transportation", 18),
    ("21 years of age or older", 21),
    ("Age 18 or older.", 18),
    ("Age: 21+", 21),
    ("Minimum Age Requirement: 18", 18),
    ("Minimum age requirement is 18 years.", 18),
    ("Must be 18yrs or older.", 18),
    ("Must be twenty-one years of age.", 21),
    ("Applicants 21 and over only.", 21),
    ("Minimum age: 18 months.", None),
    ("5 to 18 years of age or older children in our care.", None),
])
def test_requirements_read_the_age_a_posting_asks_of_the_applicant(text, age):
    assert requirements(text)["min_age"] == age


def test_an_opening_for_18_and_older_is_not_preselected_for_a_person_who_is_not():
    text = "Must be 18 years of age or older."
    under = _fit(description=text, prof=tech(work_authorization={"us_person": True, "over_18": False}))
    base = _fit(description=text)
    assert under.blocked and not under.recommended
    assert under.score == base.score - 40
    assert {"why": "asks for 18 or older", "points": -40} in under.parts
    assert "asks for 18 or older" in under.concerns
    assert not base.blocked and "asks for 18 or older" not in base.concerns
    assert sum(p["points"] for p in under.parts) == under.score


def test_an_opening_for_21_and_older_is_not_preselected_for_a_person_who_is_not():
    text = "Must be at least 21."
    wa = {"us_person": True, "over_18": True, "over_21": False}
    no = _fit(description=text, prof=tech(work_authorization=wa))
    assert no.blocked and "asks for 21 or older" in no.concerns
    assert {"why": "asks for 21 or older", "points": -40} in no.parts
    under_18 = _fit(description=text, prof=tech(work_authorization={"us_person": True, "over_18": False}))
    assert under_18.blocked and "asks for 21 or older" in under_18.concerns
    yes = _fit(description=text, prof=tech(work_authorization={**wa, "over_21": True}))
    assert not yes.blocked and yes.concerns == _fit(description="").concerns
    assert yes.score == _fit(description="").score  # a yes adds no plus


def test_an_opening_for_21_and_older_asks_a_person_who_has_not_said_to_check():
    fit = _fit(description="Must be 21 to serve alcohol.")
    plain = _fit(description="")
    assert not fit.blocked and fit.score == plain.score
    assert fit.concerns == plain.concerns + ["asks for 21 or older: check that you are"]
    assert _fit(description="Must be 18 or older.").concerns == plain.concerns  # 18: nothing to check


@pytest.mark.parametrize("said,title,blocked", [
    ("full_time", "Equipment Technician - Part Time", True),
    ("Full time", "Equipment Technician (Part-Time)", True),
    ("FT", "Equipment Technician PT", True),
    ("part_time", "Full-Time Equipment Technician", True),
    ("part time", "Equipment Technician FT", True),
    ("full_time", "Full Time Equipment Technician", False),
    ("part_time", "Part Time Equipment Technician", False),
    ("full_time", "Equipment Technician - Full time, Part time", False),
    ("full_time", "Equipment Technician Full-Time/Part-Time", False),
    ("part_time", "Equipment Technician FT/PT", False),
    ("either", "Equipment Technician - Part Time", False),
    ("any", "Equipment Technician - Part Time", False),
    ("", "Equipment Technician - Part Time", False),
    ("sometimes", "Equipment Technician - Part Time", False),
    ("full_time", "Equipment Technician", False),
    ("full_time", "Equipment Technician - Ptolemy Lab", False),
    ("part_time", "Equipment Technician - Ft. Worth", False),  # (a fort, not full time)
    ("part_time", "Equipment Technician Ft Lauderdale", False),
    ("part_time", "Equipment Technician, Ft Mohave", False),
    ("part_time", "Driver 26 ft Truck", False),  # (feet)
    ("part_time", "Equipment Technician 53ft Trailers", False),
    ("part_time", "FT Equipment Technician", True),
    ("part_time", "Equipment Technician - FT - Phoenix", True),
    ("full_time", "PT Care Technician", False),  # (a patient's, a physical therapist's: not part time)
    ("full_time", "Pt Access Representative", False),
    ("full_time", "PT Aide", False),
    ("full_time", "Physical Therapy Technician PT Clinic", False),
    ("full_time", "Rehab Technician - PT/OT", False),
    ("full_time", "Technician - PT/OT Clinic", False),
    ("full_time", "Technician OT/PT", False),
    ("full_time", "PT Equipment Technician", True),
    ("full_time", "Equipment Technician - Full/Part Time", False),  # (both)
    ("full_time", "Equipment Technician: Full & Part Time", False),
    ("part_time", "Equipment Technician Part/Full-Time", False),
    ("part_time", "Equipment Technician (Part or Full Time)", False),
    ("full_time", "Physical Therapist PT", False),
    ("PT", "Full Time Equipment Technician", True),
    ("full_time", "Equipment Technician - PT - Phoenix", True),
])
def test_a_part_time_opening_is_not_preselected_for_a_person_who_wants_full_time(said, title, blocked):
    prof = tech(preferences={**tech().data["preferences"], "schedule_type": said})
    fit = _fit(title=title, prof=prof)
    assert fit.blocked is blocked
    assert any("you want" in c for c in fit.concerns) is blocked
    assert sum(p["points"] for p in fit.parts) == fit.score


def test_an_opening_for_18_and_older_is_left_alone_for_a_person_who_has_said_only_not_21():
    wa = {"us_person": True, "over_18": True, "over_21": False}
    fit = _fit(description="Must be 18 years of age or older.", prof=tech(work_authorization=wa))
    assert not fit.blocked and not any("older" in c for c in fit.concerns)
    assert fit.score == _fit(description="", prof=tech(work_authorization=wa)).score


def test_the_employment_type_says_full_time_or_part_time_too():
    prof = tech(preferences={**tech().data["preferences"], "schedule_type": "full_time"})
    part = _fit(prof=prof, employment_type="PART_TIME")
    assert part.blocked and "part time (you want full time)" in part.concerns
    assert {"why": "part time work", "points": -15} in part.parts
    assert part.score == _fit(prof=prof).score - 15
    assert not _fit(prof=prof, employment_type="FULL_TIME").blocked
    assert not _fit(prof=prof, employment_type="Full time, Part time").blocked
    assert not _fit(prof=prof, employment_type="Full or part time").blocked
    full = _fit(prof=tech(preferences={**tech().data["preferences"], "schedule_type": "part_time"}),
                employment_type="Full-time")
    assert full.blocked and "full time (you want part time)" in full.concerns


NO_NIGHTS = {"monday": ["morning", "afternoon"], "tuesday": ["morning"]}


def _nights(grid):
    return tech(preferences={**tech().data["preferences"], "availability": grid})


@pytest.mark.parametrize("title,overnight", [
    ("Stocker - Overnight", True),
    ("Overnights Stocker", True),
    ("Warehouse Associate Night Shift", True),
    ("Warehouse Associate (Nights)", False),  # (an evening's too, at a restaurant: not said plainly)
    ("Packer 3rd Shift", True),
    ("Packer Third Shift", True),
    ("Graveyard Clerk", True),
    ("Night Auditor", True),
    ("Knight Technician", False),
    ("Nightly Cleaner", False),
    ("Cashier Days/Nights", False),
    ("Nightshift Operator", True),
    ("Night-Shift Operator", True),
    ("Over Night Stocker", True),
    ("Over-night Stocker", True),
    ("Weekend Overnight Stocker", True),
    ("Days/Overnight Stocker", False),  # (a choice of shifts)
    ("Packer - Day Shift or Night Shift", False),
    ("Night Shift / Day Shift Packer", False),
    ("Packer 1st, 2nd or 3rd Shift", False),
    ("Packer 2nd/3rd Shift", False),
    ("3rd Shift or 1st Shift Operator", False),
    ("Overnight & Day Shift Stocker", False),
    ("Cashier, Days & Overnights", False),
    ("Stocker - Evenings or Overnights", False),
    ("Stocker Overnight - Multiple Shifts", False),
    ("Cashier Day or Night", False),
    ("Cashier - All Shifts", False),
    ("Cashier", False),
])
def test_an_overnight_opening_is_not_preselected_when_the_availability_has_no_overnights(title, overnight):
    fit = _fit(title=title, prof=_nights(NO_NIGHTS))
    assert fit.blocked is overnight
    assert ("overnight work (your availability has no overnights)" in fit.concerns) is overnight
    assert sum(p["points"] for p in fit.parts) == fit.score
    if overnight:
        assert {"why": "overnight work", "points": -15} in fit.parts


def test_an_overnight_opening_is_left_alone_with_no_grid_or_an_overnight_ticked():
    title = "Stocker - Overnight"
    assert not _fit(title=title).blocked
    assert not _fit(title=title, prof=_nights({})).blocked
    assert not _fit(title=title, prof=_nights({"monday": ["morning"], "friday": ["overnight"]})).blocked
    assert _fit(title="Stocker", employment_type="Overnight", prof=_nights(NO_NIGHTS)).blocked


def test_a_profile_that_says_none_of_it_ranks_every_opening_as_before(monkeypatch):
    from job_apply import recommend as rec
    texts = ["", "Must be 18 years of age or older.", "Minimum age: 18", "Must be 21 to serve alcohol.",
             "Bachelor's degree required. 3+ years. Up to 50% travel. Night shift. U.S. person.",
             "Weekend work. Valid driver's license required. Security clearance required.",
             "18 months of experience; ages 18-24; sell to customers 21 and over."]
    titles = ["Equipment Technician", "Stocker - Overnight", "Cashier Part Time", "Night Auditor",
              "Full-Time Field Service Engineer", "Recruiter FT/PT"]
    profiles = [tech(), tech(work_authorization={"us_person": True, "over_18": True}),
                tech(preferences={**tech().data["preferences"], "schedule_type": "either"})]
    seen = 0
    for prof in profiles:
        for title in titles:
            for text in texts:
                for extra in ({}, {"employment_type": "PART_TIME"}):
                    got = _fit(title=title, description=text, prof=prof, **extra).to_dict()
                    with monkeypatch.context() as m:
                        m.setattr(rec, "_score_schedule", lambda *a: None)
                        m.setattr(rec, "_score_age", lambda *a: None)
                        before = _fit(title=title, description=text, prof=prof, **extra).to_dict()
                    if rec.requirements(text)["min_age"] == 21:
                        got["concerns"].remove("asks for 21 or older: check that you are")
                    assert got == before, (title, text, extra)
                    seen += 1
    assert seen == 3 * 6 * 7 * 2


# ---- the postings read after a search keep the pace of the sites it paced

@pytest.fixture
def site_clock(monkeypatch):
    """A clock the sleeps move, and not slept: [now, the sleeps]."""
    import job_apply.search as search_module
    from types import SimpleNamespace

    state = SimpleNamespace(now=0.0, sleeps=[])
    real = asyncio.sleep
    waiting: list[float] = []

    async def sleep(seconds, *a, **kw):
        # (a virtual clock: time moves to the earliest wake-up once every task has had its turn to ask to sleep)
        state.sleeps.append(seconds)
        target = state.now + seconds
        waiting.append(target)
        try:
            for _ in range(20):
                await real(0)
            while state.now < target:
                if target == min(waiting):
                    state.now = target
                else:
                    await real(0)
        finally:  # (a sleeper stopped while it waits must not hold the clock for the others)
            waiting.remove(target)
    monkeypatch.setattr(search_module.asyncio, "sleep", sleep)
    monkeypatch.setattr(search_module, "_now", lambda: state.now)
    return state


def read_postings_of(hosts: list[str], site_clock, fetch=None):
    """recommend() over openings on `hosts` (one each); [(host, when its read started)]."""
    starts: list[tuple[str, float]] = []

    async def search(query, location, limit):
        return {"results": [{"company": f"Co{i}", "title": "Field Service Engineer", "url": f"https://{h}/job/{i}",
                             "location": "Chandler, AZ"} for i, h in enumerate(hosts)], "errors": {}}

    async def default(url):
        starts.append((url.split("/")[2], site_clock.now))
        return Posting(url=url, description="Maintain tools. " * 30)
    asyncio.run(recommend(tech(), search, read_postings=10, fetch=fetch or default, today=TODAY))
    return starts


def pace_site(host: str):
    import job_apply.search as search_module

    async def mark():
        search_module.PACED.set(True)
        await search_module.pace(f"https://{host}/x")
    asyncio.run(mark())


def test_postings_read_after_a_search_on_a_paced_site_start_two_seconds_apart_and_others_at_once(site_clock):
    import job_apply.search as search_module

    pace_site("paced.example.com")
    starts = read_postings_of(["paced.example.com"] * 4 + ["other.example.com"] * 3, site_clock)
    paced = sorted(t for h, t in starts if h == "paced.example.com")
    assert len(paced) == 4 and all(b - a >= search_module.SITE_PAUSE for a, b in zip(paced, paced[1:])), paced
    assert [t for h, t in starts if h == "other.example.com"] == [0.0] * 3  # (never delayed)


def test_postings_waiting_their_turn_on_a_paced_site_hold_up_no_other_sites_reads(site_clock):
    """(The six reads at once were all taken by one site's postings waiting their turns, two seconds apart, and
    every other site's waited behind them.)"""
    starts: list[tuple[str, float]] = []

    async def slow(url):
        starts.append((url.split("/")[2], site_clock.now))
        await asyncio.sleep(1)
        return Posting(url=url, description="Maintain tools. " * 30)
    pace_site("paced.example.com")
    read_postings_of(["paced.example.com"] * 8 + ["other.example.com"] * 3, site_clock, slow)
    assert [t for h, t in starts if h == "other.example.com"] == [0.0] * 3
    paced = sorted(t for h, t in starts if h == "paced.example.com")
    assert len(paced) == 8 and all(b - a >= 2.0 for a, b in zip(paced, paced[1:])), paced


def test_postings_on_sites_never_paced_are_read_six_at_once_as_before(site_clock):
    reading = peak = 0

    async def slow(url):
        nonlocal reading, peak
        reading += 1
        peak = max(peak, reading)
        await asyncio.sleep(1)
        reading -= 1
        return Posting(url=url, description="Maintain tools. " * 30)
    read_postings_of([f"site{i}.example.com" for i in range(10)], site_clock, slow)
    assert peak == 6


def test_a_refusal_on_a_paced_posting_read_is_handled_as_on_any_other(site_clock):
    import httpx

    from job_apply.postings import fetch_posting

    def run(host, status):
        asked: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.host)
            return httpx.Response(status)

        client = httpx.AsyncClient(transport=httpx.MockTransport(answer))

        async def fetch(url):
            return await fetch_posting(url, client=client)
        read_postings_of([host], site_clock, fetch)
        return len(asked)
    pace_site("paced.example.com")
    for status in (403, 429):
        assert run("paced.example.com", status) == run("other.example.com", status) >= 1


def test_a_searchs_postings_are_read_on_one_client(monkeypatch):
    """A client each read made a new connection (and TLS handshake) for every posting."""
    from job_apply import postings

    made = []

    class Counted(httpx.AsyncClient):
        def __init__(self, *a, **kw):
            made.append(1)
            kw["transport"] = httpx.MockTransport(lambda r: httpx.Response(
                200, text="<html><head><title>Field Service Engineer</title></head><body><p>"
                          + "Maintain equipment at customer sites. " * 20 + "</p></body></html>"))
            super().__init__(*a, **kw)

    monkeypatch.setattr(postings.httpx, "AsyncClient", Counted)

    async def search(query, location, limit):
        return {"results": [{"company": f"C{n}", "title": "Field Service Engineer", "location": "Phoenix, AZ",
                             "url": f"https://jobs.example.com/{n}"} for n in range(4)]}
    out = asyncio.run(recommend(Profile.load(), search))
    assert len(out["results"]) == 4 and all("posting" in r for r in out["results"]) and len(made) == 1


def test_a_postings_text_is_kept_a_week_and_read_again_after(monkeypatch, job_apply_home):
    """A second search read every posting again. Never kept for the live check (JOB_APPLY_NEVER_SUBMIT=1)."""
    from job_apply import postings
    from job_apply import search as sites

    read: list[str] = []

    class Mocked(httpx.AsyncClient):
        def __init__(self, *a, **kw):
            def answer(request):
                read.append(str(request.url))
                return httpx.Response(200, text="<html><head><title>Field Service Engineer</title></head><body><p>"
                                      + "Maintain equipment at customer sites. " * 20 + "</p></body></html>")
            kw["transport"] = httpx.MockTransport(answer)
            super().__init__(*a, **kw)

    monkeypatch.setattr(postings.httpx, "AsyncClient", Mocked)
    wall = [1_700_000_000.0]
    monkeypatch.setattr(sites, "_today", lambda: wall[0])
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT", raising=False)

    async def search(query, location, limit):
        return {"results": [{"company": "C", "title": "Field Service Engineer", "location": "Phoenix, AZ",
                             "url": "https://jobs.example.com/1"}]}

    def again():
        read.clear()
        return asyncio.run(recommend(Profile.load(), search))["results"][0]

    assert "posting_kept" not in again() and len(read) == 1
    kept = again()
    assert not read and kept["posting_kept"] and kept["posting"]["description"]
    wall[0] += 7 * 86400 + 1
    assert "posting_kept" not in again() and len(read) == 1
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    assert "posting_kept" not in again() and len(read) == 1

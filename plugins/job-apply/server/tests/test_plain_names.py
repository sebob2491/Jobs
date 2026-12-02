"""C1: the employer's name, not the job system's. No browser; made-up names only."""

import re

import pytest
from test_pause_messages import _driver_source

from job_apply import pipeline
from job_apply.pipeline import Run

WORKDAY = "https://examplefab.wd1.myworkdayjobs.com/en-US/careers/job/Example-Technician_R1"


@pytest.mark.parametrize("name, owned", [
    ("Deloitte", "Deloitte's"),
    ("Phoenix Children's", "Phoenix Children's"),
    ("Phoenix Children’s", "Phoenix Children’s"),
    ("Texas Instruments", "Texas Instruments'"),
    ("Siemens", "Siemens'"),
    ("CVS", "CVS's"),
    ("Lowe's", "Lowe's"),
    ("Charles Schwab", "Charles Schwab's"),
    ("Dillard's", "Dillard's"),
    ("Lockheed Martin Aeronautics", "Lockheed Martin Aeronautics'"),
    ("  Example Fab  ", "Example Fab's"),
    ("", ""),
])
def test_possessive_of_an_employer_name(name, owned):
    assert pipeline._possessive(name) == owned


def test_site_and_whose_name_the_employer_not_the_job_system():
    r = Run(1, "Technician", "Example Fab")
    data = {"url": WORKDAY}
    assert pipeline._site(r, data) == "Example Fab's site"
    assert pipeline._whose(r, data) == "Example Fab's"
    assert pipeline._password_said(data) == "your saved Workday password"
    # (no company: never "the site's site")
    nobody = Run(2, "Technician", "")
    assert pipeline._site(nobody, data) == "the site" and pipeline._whose(nobody, data) == "the site's"
    # (a job board's own page)
    assert pipeline._site(r, {"url": "https://www.indeed.com/viewjob?jk=abc"}) == "Indeed's site"
    # (an employer's own site has no saved password of its own)
    own = {"url": "https://careers.example-fab.example/jobs/1"}
    assert pipeline._site(r, own) == "Example Fab's site" and pipeline._password_said(own) == "your saved password"
    # (the run's own address, where the page's isn't given)
    r.url = "https://www.indeed.com/viewjob?jk=abc"
    assert pipeline._whose(r, {}) == "Indeed's"
    assert pipeline._whose(Run(3, "Technician", "Phoenix Children's"), own) == "Phoenix Children's"


def test_no_message_says_a_site_twice():
    source = _driver_source()
    # (an owner made of the page's site, then another 's: "Deloitte's site's page", "Workday's page")
    assert not re.findall(r"\{(?:pipeline\.)?_site\([^{}]*\)\}['’]s", source)
    # (a local that came from _site, written as an owner)
    for body in re.split(r"(?m)^\s*(?:async )?def ", source):
        if re.search(r"(?m)^\s*site\s*=\s*(?:pipeline\.)?_site\(", body):
            assert not re.search(r"\{site\}['’]s", body), body[:80]
    assert "'s's" not in source and "site's site" not in source

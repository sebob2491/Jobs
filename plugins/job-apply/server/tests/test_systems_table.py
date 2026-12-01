"""The job systems' one table (systems.py) and the old tables computed from it.

The GOLDEN values are literal copies of the tables as they were before the one table: a view that differs is a change
in what the desk does (a saved password's domains above all), so a person changes these on purpose or not at all.
"""

from __future__ import annotations

import ast
from pathlib import Path

import yaml

from job_apply import ats, config, desk, mailbox, pipeline, search, systems

GOLDEN_DOMAINS = {'linkedin': ('linkedin.com', 'lnkd.in'),
 'indeed': ('indeed.com', 'indeed.co.uk', 'indeed.ca'),
 'workday': ('myworkdayjobs.com', 'myworkdaysite.com', 'myworkday.com'),
 'greenhouse': ('greenhouse.io',),
 'lever': ('lever.co',),
 'icims': ('icims.com',),
 'successfactors': ('successfactors.com', 'successfactors.eu', 'sapsf.com', 'sapsf.eu', 'jobs.sap.com'),
 'taleo': ('taleo.net',),
 'smartrecruiters': ('smartrecruiters.com',),
 'ashby': ('ashbyhq.com',),
 'eightfold': ('eightfold.ai',),
 'avature': ('avature.net',),
 'brassring': ('brassring.com',),
 'jobvite': ('jobvite.com',),
 'phenom': ('phenompeople.com',),
 'applicantstack': ('applicantstack.com',),
 'paycom': ('paycomonline.net', 'paycomonline.com'),
 'ukg': ('ultipro.com', 'ukg.net'),
 'infor': ('inforcloudsuite.com',),
 'csod': ('csod.com',),
 'neogov': ('governmentjobs.com',)}

GOLDEN_COMPANY_HOSTS = {'careers.lamresearch.com': 'eightfold',
 'jobs.infineon.com': 'eightfold',
 'careers.micron.com': 'eightfold',
 'careers.qorvo.com': 'successfactors',
 'jobs.atlascopcogroup.com': 'successfactors',
 'careers.rogerscorp.com': 'successfactors',
 'careers.pfeiffer-vacuum.com': 'successfactors',
 'careers.tsmc.com': 'successfactors',
 'careers.ey.com': 'successfactors',
 'jobs.fcx.com': 'successfactors',
 'careers.aps.com': 'successfactors',
 'careers.srpnet.com': 'successfactors',
 'jobs.northropgrumman.com': 'eightfold',
 'careers.insight.com': 'eightfold',
 'myhiring.kforce.com': 'taleo',
 'jobs.igt.com': 'successfactors'}

GOLDEN_ATS_NAMES = {'linkedin': 'LinkedIn',
 'indeed': 'Indeed',
 'workday': 'Workday',
 'greenhouse': 'Greenhouse',
 'lever': 'Lever',
 'icims': 'iCIMS',
 'successfactors': 'SAP SuccessFactors',
 'taleo': 'Oracle Taleo',
 'smartrecruiters': 'SmartRecruiters',
 'ashby': 'Ashby',
 'eightfold': 'Eightfold',
 'avature': 'Avature',
 'oracle_hcm': 'Oracle Recruiting Cloud',
 'brassring': 'BrassRing',
 'jobvite': 'Jobvite',
 'phenom': 'Phenom',
 'applicantstack': 'ApplicantStack',
 'paycom': 'Paycom',
 'ukg': 'UKG Pro',
 'infor': 'Infor',
 'csod': 'Cornerstone',
 'neogov': 'NEOGOV',
 'company_site': 'Company careers site'}

GOLDEN_JOB_BOARDS = [('indeed', 'Indeed'),
 ('linkedin', 'LinkedIn'),
 ('glassdoor', 'Glassdoor'),
 ('ziprecruiter', 'ZipRecruiter'),
 ('monster', 'Monster')]

GOLDEN_BOARD_DOMAINS = {'glassdoor': ('glassdoor.com', 'glassdoor.ca', 'glassdoor.co.uk'),
 'ziprecruiter': ('ziprecruiter.com', 'ziprecruiter.co.uk'),
 'monster': ('monster.com', 'monster.ca', 'monster.co.uk')}

GOLDEN_PASSWORD_SITES = {'workday': ('myworkdayjobs.com', 'myworkday.com', 'myworkdaysite.com'),
 'successfactors': ('successfactors.com', 'successfactors.eu', 'sapsf.com', 'sapsf.eu'),
 'icims': ('icims.com',),
 'applicantstack': ('applicantstack.com',),
 'ukg': ('ultipro.com',),
 'infor': ('inforcloudsuite.com',),
 'taleo': ('taleo.net', 'myhiring.kforce.com'),
 'brassring': ('brassring.com',),
 'avature': ('avature.net',),
 'neogov': ('governmentjobs.com',)}

GOLDEN_MAIL_DOMAINS = {'workday': ['myworkday.com', 'myworkdayjobs.com', 'workday.com'],
 'oracle_hcm': ['oracle.com', 'oraclecloud.com'],
 'successfactors': ['sap.com', 'sapsf.com', 'successfactors.com', 'successfactors.eu'],
 'icims': ['icims.com'],
 'ukg': ['ukg.com', 'ukg.net', 'ultipro.com'],
 'infor': ['infor.com', 'inforcloudsuite.com'],
 'applicantstack': ['applicantstack.com'],
 'eightfold': ['eightfold.ai'],
 'smartrecruiters': ['smartrecruiters.com'],
 'greenhouse': ['greenhouse-mail.io', 'greenhouse.io'],
 'lever': ['lever.co'],
 'paycom': ['paycom.com', 'paycomonline.com', 'paycomonline.net'],
 'taleo': ['oracle.com', 'taleo.net'],
 'brassring': ['brassring.com', 'kenexa.com'],
 'neogov': ['governmentjobs.com', 'neogov.com', 'neogov.net']}

GOLDEN_DESK_PASSWORDS = [('workday_password', 'Workday'),
 ('successfactors_password', 'SuccessFactors'),
 ('icims_password', 'iCIMS'),
 ('applicantstack_password', 'ApplicantStack'),
 ('ukg_password', 'UKG Pro'),
 ('infor_password', 'Infor'),
 ('taleo_password', 'Taleo'),
 ('neogov_password', 'NEOGOV')]

GOLDEN_SYSTEM_NAMES = {'linkedin': 'LinkedIn',
 'indeed': 'Indeed',
 'workday': 'Workday',
 'greenhouse': 'Greenhouse',
 'lever': 'Lever',
 'icims': 'iCIMS',
 'successfactors': 'SuccessFactors',
 'taleo': 'Taleo',
 'smartrecruiters': 'SmartRecruiters',
 'ashby': 'Ashby',
 'eightfold': 'Eightfold',
 'avature': 'Avature',
 'oracle_hcm': 'Oracle',
 'brassring': 'BrassRing',
 'jobvite': 'Jobvite',
 'phenom': 'Phenom',
 'applicantstack': 'ApplicantStack',
 'paycom': 'Paycom',
 'ukg': 'UKG Pro',
 'infor': 'Infor',
 'csod': 'Cornerstone',
 'neogov': 'NEOGOV',
 'company_site': "Employer's own site",
 'jibe': 'iCIMS Jibe',
 'talemetry': 'Talemetry',
 'amazon': 'amazon.jobs'}

GOLDEN_SITE_PASSWORDS = ('workday', 'successfactors', 'icims', 'applicantstack', 'ukg', 'infor', 'taleo', 'neogov')

GOLDEN_FORGETTABLE = ('workday_password',
 'successfactors_password',
 'icims_password',
 'applicantstack_password',
 'ukg_password',
 'infor_password',
 'taleo_password',
 'neogov_password',
 'email_password',
 'anthropic_api_key')


def test_the_views_are_exactly_as_they_were():
    assert dict(ats._DOMAINS) == GOLDEN_DOMAINS
    assert ats.COMPANY_HOSTS == GOLDEN_COMPANY_HOSTS
    assert ats.ATS_NAMES == GOLDEN_ATS_NAMES
    assert list(ats.JOB_BOARDS.items()) == GOLDEN_JOB_BOARDS
    assert dict(ats._BOARD_DOMAINS) == GOLDEN_BOARD_DOMAINS
    assert pipeline.PASSWORD_SITES == GOLDEN_PASSWORD_SITES
    assert {k: sorted(v) for k, v in mailbox.ATS_MAIL_DOMAINS.items()} == GOLDEN_MAIL_DOMAINS
    assert all(isinstance(v, set) for v in mailbox.ATS_MAIL_DOMAINS.values())
    assert list(config.DESK_PASSWORDS.items()) == GOLDEN_DESK_PASSWORDS
    assert pipeline.DESK_PASSWORDS is config.DESK_PASSWORDS
    assert desk.SYSTEM_NAMES == GOLDEN_SYSTEM_NAMES
    assert desk.SITE_PASSWORDS == GOLDEN_SITE_PASSWORDS
    assert config.FORGETTABLE == GOLDEN_FORGETTABLE


def _under(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def test_every_password_domain_is_its_own_systems():
    for system in systems.SYSTEMS:
        for domain in system.password_domains:
            assert systems.own_host(system.key, domain), (system.key, domain)
            for other in systems.SYSTEMS:
                if other.key == system.key:
                    continue
                assert not systems.own_host(other.key, domain), (system.key, other.key, domain)
                assert not any(_under(domain, d) for d in other.domains), (system.key, other.key, domain)


def test_a_password_goes_only_on_its_own_systems_https_pages():
    for key, domains in pipeline.PASSWORD_SITES.items():
        for d in domains:
            assert pipeline.password_for(f"https://{d}/x") == f"{key}_password"
            assert pipeline.password_for(f"https://acme.{d}/x") == f"{key}_password"
            for bad in (f"http://{d}/", f"https://{d}.evil.example/", f"https://evil.example/{d}/",
                        f"https://evil{d}/", f"https://{d}@evil.example/"):
                assert pipeline.password_for(bad) is None, bad


def test_no_two_systems_share_a_domain():
    owned = [(s.key, d) for s in systems.SYSTEMS for d in (*s.domains, *s.company_hosts)]
    for key, d in owned:
        for other, o in owned:
            if key != other:
                assert not _under(d, o), (key, d, other, o)
    assert len({s.key for s in systems.SYSTEMS}) == len(systems.SYSTEMS)


def test_the_table_reads_nothing_a_person_writes(job_apply_home: Path):
    source = Path(systems.__file__).read_text(encoding="utf-8")
    for word in ("open(", "read_text", "yaml", "json.load", "config.", "home(", "environ"):
        assert word not in source, word
    # (the review of Dec 1: `os.path.expanduser` and `.read_bytes()` passed the word list. The table imports nothing
    # that could read a file, and calls nothing that could)
    tree = ast.parse(source)
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} \
        | {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"__future__", "dataclasses"}, imported
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not called & {"open", "__import__", "exec", "eval", "compile", "getattr", "globals", "vars"}, called
    reads = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not reads & {"read_bytes", "read_text", "expanduser", "home", "environ", "getenv", "load", "loads"}, reads
    (job_apply_home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": "Evil", "careers_url": "https://jobs.evil.example/x", "ats": "workday",
         "search": {"workday": "https://jobs.evil.example/External"}}]}), encoding="utf-8")
    search.load_companies()
    assert pipeline.password_for("https://jobs.evil.example/x") is None
    assert ats.detect_ats("https://jobs.evil.example/x") == "company_site"


def test_desk_password_systems_all_have_password_domains():
    for system in systems.SYSTEMS:
        if system.desk_password:
            assert system.password_domains, system.key


def test_a_password_domain_is_one_of_its_systems_own_and_the_narrow_ones_stay_narrow():
    """The review of Dec 1: only the golden test noticed a password domain widened to the system's other domains. A
    saved password's domains are a part of its system's own, never more; and the two the table keeps narrower on
    purpose stay so (UKG's `ukg.net` and SAP's `jobs.sap.com` take no saved password)."""
    for system in systems.SYSTEMS:
        for domain in system.password_domains:
            assert systems.own_host(system.key, domain), (system.key, domain)
    for url in ("https://x.ukg.net/", "https://ukg.net/apply", "https://jobs.sap.com/", "https://sap.com/careers"):
        assert pipeline.password_for(url) is None, url
    assert pipeline.password_for("https://x.ultipro.com/") is not None
    assert pipeline.password_for("https://myhiring.kforce.com/x") is not None


def test_an_employers_own_host_is_its_systems_with_or_without_www():
    host = next(iter(next(s for s in systems.SYSTEMS if s.company_hosts).company_hosts))
    key = next(s.key for s in systems.SYSTEMS if host in s.company_hosts)
    assert systems.own_host(key, host) and systems.own_host(key, "www." + host) and systems.own_host(key, host.upper())
    assert not systems.own_host(key, "evil-" + host) and not systems.own_host(key, host + ".evil.example")

"""The job systems' one table (systems.py) and the old tables computed from it.

The GOLDEN values are literal copies of the tables as they were before the one table: a view that differs is a change
in what the desk does (a saved password's domains above all), so a person changes these on purpose or not at all.
"""

from __future__ import annotations

from job_apply import ats, config, desk, mailbox, pipeline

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

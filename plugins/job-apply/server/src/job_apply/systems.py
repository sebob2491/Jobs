"""The job systems, in one table: each one's name, its own domains, where a saved password may be typed, and the
addresses it mails from.

The tables in ats.py, pipeline (PASSWORD_SITES), mailbox (ATS_MAIL_DOMAINS), the config module (DESK_PASSWORDS) and the
desk module (SYSTEM_NAMES) are views computed from `SYSTEMS`: add a system or a domain here, once.

Shipped code only. It imports nothing but the standard library and reads no file: nothing a person writes (the
profile, their own list of employers, settings) can add a domain here, least of all one a saved password goes onto.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class System:
    key: str                      # "workday"
    name: str                     # its name ("SAP SuccessFactors")
    short: str = ""               # the page's shorter name where it has one ("SuccessFactors"); "" = name
    domains: tuple[str, ...] = ()  # its own domains: an address is the system's on one or under one
    shared: bool = True           # domains go in ats._DOMAINS (False: a board only ats.job_board reads)
    company_hosts: tuple[str, ...] = ()  # employers' own hosts that run it (ats.COMPANY_HOSTS)
    password_domains: tuple[str, ...] = ()  # where a saved password may be typed (pipeline.PASSWORD_SITES); () none
    desk_password: bool = False   # the page lets the person save one (DESK_PASSWORDS)
    mail_domains: frozenset[str] | None = None  # where its codes and links come from; None: not in the mail table
    board: bool = False           # a job board (ats.JOB_BOARDS)
    in_ats_names: bool = True     # False for the boards that aren't a way to apply (glassdoor, ziprecruiter, monster)


SYSTEMS: tuple[System, ...] = (
    System("workday", "Workday", domains=("myworkdayjobs.com", "myworkdaysite.com", "myworkday.com"),
           password_domains=("myworkdayjobs.com", "myworkday.com", "myworkdaysite.com"), desk_password=True,
           mail_domains=frozenset({"myworkday.com", "workday.com", "myworkdayjobs.com"})),
    System("successfactors", "SAP SuccessFactors", short="SuccessFactors",
           domains=("successfactors.com", "successfactors.eu", "sapsf.com", "sapsf.eu", "jobs.sap.com"),
           company_hosts=("careers.qorvo.com", "jobs.atlascopcogroup.com",
                          # (and the rest whose search runs on their own address: the review of Oct 15 found these
                          # read as a plain company site, so a code from SuccessFactors' mail wasn't taken for
                          # theirs; test_every_listed_own_address_system_is_known)
                          "careers.rogerscorp.com", "careers.pfeiffer-vacuum.com", "careers.tsmc.com",
                          "careers.ey.com", "jobs.fcx.com",
                          # the phoenix-metro list
                          "careers.aps.com", "careers.srpnet.com",
                          # the las-vegas list
                          "jobs.igt.com"),
           password_domains=("successfactors.com", "successfactors.eu", "sapsf.com", "sapsf.eu"),
           desk_password=True,
           mail_domains=frozenset({"successfactors.com", "successfactors.eu", "sapsf.com", "sap.com"})),
    System("icims", "iCIMS", domains=("icims.com",), password_domains=("icims.com",), desk_password=True,
           mail_domains=frozenset({"icims.com"})),
    System("applicantstack", "ApplicantStack", domains=("applicantstack.com",),
           password_domains=("applicantstack.com",), desk_password=True,
           mail_domains=frozenset({"applicantstack.com"})),
    System("ukg", "UKG Pro", domains=("ultipro.com", "ukg.net"), password_domains=("ultipro.com",),
           desk_password=True, mail_domains=frozenset({"ultipro.com", "ukg.com", "ukg.net"})),
    System("infor", "Infor", domains=("inforcloudsuite.com",), password_domains=("inforcloudsuite.com",),
           desk_password=True, mail_domains=frozenset({"infor.com", "inforcloudsuite.com"})),
    # Taleo's password domains are also an employer's own career section that Oracle hosts on the employer's address
    # (Kforce's myhiring.kforce.com, the phoenix-metro list): named here one by one.
    System("taleo", "Oracle Taleo", short="Taleo", domains=("taleo.net",),
           company_hosts=("myhiring.kforce.com",), password_domains=("taleo.net", "myhiring.kforce.com"),
           desk_password=True, mail_domains=frozenset({"taleo.net", "oracle.com"})),
    # NEOGOV: public agencies' boards (www.governmentjobs.com/careers/<agency>), its sign-in (/app/signin) and its
    # applications, all on governmentjobs.com; one account there serves every agency (its sign-in is on that same host)
    System("neogov", "NEOGOV", domains=("governmentjobs.com",), password_domains=("governmentjobs.com",),
           desk_password=True,
           # (its new account's confirmation link)
           mail_domains=frozenset({"governmentjobs.com", "neogov.com", "neogov.net"})),
    System("indeed", "Indeed", domains=("indeed.com", "indeed.co.uk", "indeed.ca"), board=True),
    System("linkedin", "LinkedIn", domains=("linkedin.com", "lnkd.in"), board=True),
    System("glassdoor", "Glassdoor", domains=("glassdoor.com", "glassdoor.ca", "glassdoor.co.uk"), shared=False,
           board=True, in_ats_names=False),
    System("ziprecruiter", "ZipRecruiter", domains=("ziprecruiter.com", "ziprecruiter.co.uk"), shared=False,
           board=True, in_ats_names=False),
    System("monster", "Monster", domains=("monster.com", "monster.ca", "monster.co.uk"), shared=False,
           board=True, in_ats_names=False),
    System("greenhouse", "Greenhouse", domains=("greenhouse.io",),
           mail_domains=frozenset({"greenhouse.io", "greenhouse-mail.io"})),
    System("lever", "Lever", domains=("lever.co",), mail_domains=frozenset({"lever.co"})),
    System("smartrecruiters", "SmartRecruiters", domains=("smartrecruiters.com",),
           mail_domains=frozenset({"smartrecruiters.com"})),
    System("ashby", "Ashby", domains=("ashbyhq.com",)),
    System("eightfold", "Eightfold", domains=("eightfold.ai",),
           company_hosts=("careers.lamresearch.com", "jobs.infineon.com", "careers.micron.com",
                          # the phoenix-metro list
                          "jobs.northropgrumman.com", "careers.insight.com"),
           mail_domains=frozenset({"eightfold.ai"})),
    System("avature", "Avature", domains=("avature.net",), password_domains=("avature.net",)),
    # (its hosts are ats._ORACLE_HOST's rule, not a domain)
    System("oracle_hcm", "Oracle Recruiting Cloud", short="Oracle",
           mail_domains=frozenset({"oracle.com", "oraclecloud.com"})),
    # (IBM Kenexa BrassRing: Kenexa's own domain too)
    System("brassring", "BrassRing", domains=("brassring.com",), password_domains=("brassring.com",),
           mail_domains=frozenset({"brassring.com", "kenexa.com"})),
    System("jobvite", "Jobvite", domains=("jobvite.com",)),
    System("phenom", "Phenom", domains=("phenompeople.com",)),
    System("paycom", "Paycom", domains=("paycomonline.net", "paycomonline.com"),
           mail_domains=frozenset({"paycom.com", "paycomonline.net", "paycomonline.com"})),
    System("csod", "Cornerstone", domains=("csod.com",)),  # Cornerstone OnDemand: <company>.csod.com
    System("company_site", "Company careers site", short="Employer's own site"),
)

_BY_KEY = {s.key: s for s in SYSTEMS}


def by_key(key: str | None) -> System | None:
    return _BY_KEY.get(key or "")


def own_host(key: str, host: str) -> bool:
    """Whether a host is the system's own: one of its domains or under one, or an employer's host that runs it."""
    system = _BY_KEY.get(key)
    host = (host or "").lower().rstrip(".")
    if system is None or not host:
        return False
    bare = host[4:] if host.startswith("www.") else host  # (as ats.detect_ats reads an employer's own host)
    return bare in system.company_hosts or any(host == d or host.endswith("." + d) for d in system.domains)

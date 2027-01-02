"""Every shipped employer on Oracle Recruiting has a domain of its own the desk takes its emailed code from: Oracle
often mails it from the employer's own, and from an address not allowed it is passed over."""

from job_apply import pipeline
from job_apply.search import every_employer

# Not sure which domain is its own: it left Honeywell in 2026 (the person can name theirs on the job's card)
UNSURE = {"Honeywell Aerospace"}


def test_every_shipped_oracle_employer_has_a_mail_domain_of_its_own():
    oracle = [c for c in every_employer(shipped=True)
              if c.get("ats") == "oracle_hcm" or pipeline.detect_ats(str(c.get("careers_url") or "")) == "oracle_hcm"]
    assert oracle
    without = {c["name"] for c in oracle if not pipeline._employer_mail_domains(
        c["name"], {pipeline.host_of(str(c.get("careers_url") or ""))})}
    assert without == UNSURE

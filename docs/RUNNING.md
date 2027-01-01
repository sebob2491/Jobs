# Running, testing and checking live

Moved here from CLAUDE.md word for word. Read the part you need (grep the script's or the check's name).

## Running things (from `plugins/job-apply/server`)

- Tests: `JOB_APPLY_CHROMIUM_PATH=/opt/pw-browsers/chromium uv run pytest -q -n 12 tests`.
  - 12 workers on a 4-core machine (CI's too): the suite waits on pages more than it computes.
  - The full suite takes about 10 minutes on a 4-core session (16 at `-n 6`; Dec 14).
    Locally, run the affected test files, ruff and mypy; the PR's required checks run the full suite.
    Add `-m "not slow"` for a quicker run: it leaves out the tests marked `@pytest.mark.slow`.
  - The desk's waits are shortened for the tests in conftest's `FAST_WAITS` (polls, settles, waits for what a mock
    site never draws: `test_suite_order.py` checks each is only shorter than the person's); a test whose page draws
    later than those sets the desk's own wait itself, or opts out with `@pytest.mark.real_waits`. A wait added to the
    desk that the mock sites sit out belongs there too. In tests, `yaml.safe_load` parses each text once (conftest).
  - `uv run python scripts/dev_test.py` runs the tests that import what changed since the branch left
    `origin/main`, and for the desk's page the tests that open it (`--deep`: and what imports that; `--all`:
    everything; `--list`: only say which), with `-n 8 --ff`; any other argument goes to pytest (`--lf`, `-x`, `-k`).
  - CI runs it in eight parts on separate machines under Python 3.13: `JOB_APPLY_TEST_SHARD=1/8` (to `8/8`) runs one
    part; `scripts/warm_tests.py` first writes pytest's rewritten test files once, for all the workers. Python 3.10
    runs the tests that need no browser, in one part (`JOB_APPLY_NO_BROWSER=1`: a test using `srv` or the event loop
    is left out, and `browser_available()` says no; the owner's call, Dec 14).
    Each part starts its slow tests first (`JOB_APPLY_SLOW_FIRST=1` with `--maxschedchunk=1`), so none
    is left running alone at the end. A test that takes 20 s or more in a part's `--durations` list
    gets the mark.
  - CI also runs it on Windows, in four parts (`windows (Python 3.13, part n/4)`, and `windows` for all four), the
    owner's platform. Those checks aren't required (a failure doesn't block the merge), so look at them yourself.
    Windows reads and
    writes text as cp1252 unless told otherwise: give every text file `encoding="utf-8"`, tests too.
    Build paths with pathlib (`as_posix()` for a relative path shown, `Path.as_uri()` for `file://`).
  - The `weekly` workflow (Mondays, or by hand) audits the lock's packages (pip-audit: a finding fails it) and
    lists the week's failed tests in its summary, flakes first (`scripts/flake_rate.py`: a test that failed on a
    commit whose tests passed in another run or attempt), then each job family's runs, failed jobs and tests, and
    the Windows-only rate (runs that failed on Windows alone). `windows` can be made a required check once that
    rate stays under about 2% for four weeks (the owner's call).
  - The mutation pass (`uv run python scripts/mutation_pass.py --sample 120 --jobs 2`, about 5 minutes; also a
    `weekly` job that fails under its `FLOOR`): small changes to the answer rules (`_resolve_field`, `choose_option`,
    `_answer_bank`, `never.py`), each run against `test_autofill.py` and `test_never_for_them.py`. A survivor (a
    change no test noticed) gets a test, or an entry with its reason in `scripts/mutation_equivalents.txt`; `--ids`
    reruns it once the test is written.
  - The answer rules' fuzz (`tests/test_properties.py::test_resolve_field_never_claims_more_than_the_profile_says`):
    4,000 seeded labels, none of whose answers may say more than conftest's profile does (a planted "Master's: Yes"
    rule fails it). A new word real questions use goes in its `FUZZ_WORDS`.
  - Its `coverage` job runs the suite once with `--cov=job_apply --cov-report=json:coverage.json`, then
    `uv run python scripts/coverage_floor.py coverage.json`: a module under its floor (the script's `FLOORS`, the
    measure less two points) fails it, and the 20 functions with the most lines never run go in its summary.
    Raise a floor when a module's tests grow (`--suggest` prints the floors a report would set); a new module
    without one is named, not failed.
  - Its `evals` job runs the skills evals (`plugins/job-apply/evals`: a case per skill, a case per rule above that
    Claude itself keeps, one where no skill may fire) with `claude plugin eval` (Claude Code 2.1.302), against
    mocks of every job-apply tool and a Gmail stand-in (no browser, site or inbox), on the `ANTHROPIC_API_KEY`
    repository secret: each case once on Sonnet, `--threshold 0.8`, `--max-cost-usd 3`. Without the secret it
    skips with a notice; the owner sets it once (Settings > Secrets and variables > Actions). Offline,
    `tests/test_evals.py` checks the cases parse, name a skill, quote their rule as written here, and that the
    mocks answer exactly server.py's tools: a new tool needs `evals/mocks/job-apply/<tool>.md`, and `_tools.json`
    refreshed (`uv run --no-project python scripts/mcp_handshake.py --save-tools ../evals/mocks/job-apply/_tools.json`).
    Run by hand (it spends API credit): `claude plugin eval . --trust-plugin --ablation none --runs 1 --no-publish`
    from `plugins/job-apply`; the CLI refuses a plugin folder holding hard links, as a `uv sync`'d `server/.venv`
    does unless made with `UV_LINK_MODE=copy`.
- A saved page offline: `uv run job-apply-doctor --replay <debug folder | fixture .html> [--profile p] [--json]`
  says what the desk reads and decides there (page kind, button, CAPTCHA, each box's plan by rule name, agreement
  verdicts), with no network. A stop's folder also holds `stop.json` (code, reason, the desk's last action, the
  errors and the words around the first, scrubbed as a report is).
- Live checks against real employer sites: `uv run python scripts/live_smoke.py`.
  - Add `--pipeline --fake-passwords --parallel 4` to drive the Job Desk pipeline. The full run takes about 6 minutes.
  - Add `--lists phoenix-metro` to check another list, and `--role hr` (or `--role finance`) to look
    for HR (or finance) jobs, or `--role retail` for store jobs, as an applicant with that background (the default is
    technician jobs).
  - Add `--profile-shape awkward` (with `--pipeline`; never `--test-identity` or `--fixtures`) to apply with the fake
    profile in an awkward shape (`live_profile.awkward`: its job with no end date, two coursework entries at one school
    with `degree: ""`, a GED, a second phone). The nightly runs it on Sundays as the `awkward` check (artifact
    `shape-awkward`, never compared with the last run nor written to an issue), and its shapes job prints
    `nightly_summary.py --compare-shapes <live-pipeline> <shape-awkward>` in the run's summary: the employers where the
    awkward profile got less far than the plain one, and the values audit's warnings only it drew.
  - The search check (no `--pipeline`, no `--role`) asks each employer for its own list's role and state
    (`live_identity.search_roles`; an hourly list's employer the store jobs'), puts one Workday data centre's employers
    in one process (`data_centre_groups`), and prints a `::warning::` line where a site counts openings in the area and
    the desk kept none (for an hourly Oracle site that gave no count, one request by distance). An employer
    whose site answers with nothing for its role is asked once more with no title (never one that refused): openings
    then make it "works", "none for this role", not "empty".
  - Add `--save-postings <dir>` (the search check, not `--pipeline`) to save each job system's first posting API
    answer, scrubbed, as `<dir>/<system>.json`: the form of the posting readers' fixtures (`tests/fixtures/postings`,
    made up today). Look one over before it replaces a made-up one (the repo is public).
  - It forces a fake profile and `JOB_APPLY_NEVER_SUBMIT=1`, so nothing can be submitted. The fake profile has
    `accept_cookies` on, so a banner with no way to decline (Texas Instruments') is accepted (the owner asked, Oct 13).
  - Each application goes as far as the rules let it, for the most to fix from (the owner, Oct 13): 5 minutes a round,
    up to 5 rounds of questions answered, and one Resume pressed on a stop (none where an Oracle site said "try again
    later": its refusal stands). Keep it so: what the rules leave to the person (bot checks, CAPTCHAs, submitting)
    still stops it.
    The fake profile has a test resume made for the run. With `LIVE_TEST_EMAIL` set, the employers
    that refuse its example.com address (`live_identity.INBOX_AT`: Onto Innovation, Robert Half) get
    the test inbox's address instead (masked; still no accounts, no mail read: the owner's call, Oct 11).
  - `--pipeline --test-identity` applies as the test identity instead ("Jobdesk Test", with an inbox
    of its own) at the employers in `scripts/test_identity_employers.yaml`: it makes their accounts
    and reads their emailed codes, and still never submits. It needs `LIVE_TEST_EMAIL`,
    `LIVE_TEST_EMAIL_PASSWORD` and `LIVE_TEST_SITE_PASSWORD` in the environment (setting them up:
    `scripts/TEST_IDENTITY.md`), refuses to start without them, and masks them in all it prints
    and writes. The nightly's `accounts` check runs it once the repository has them as secrets, with
    `--everywhere`: at every employer on the lists in `live_identity.LIST_ROLES` (about 130), a code-sending
    system's employers in one `--parallel` group (one inbox).
  - Each check's machine audits what it wrote (`scripts/live_audit.py`): a consent the desk never gives (a newsletter,
    job alerts, a talent community, marketing, texts or calls, arbitration, at-will, a waiver), a submit, or the test
    identity's secrets, an emailed code or a security answer in a file fail that job with an `::error::` line each.
    So does an agreement that holds a waiver, an arbitration agreement or a sign-up in so many words: each notice,
    terms page, attestation or account box the desk agreed to (`pipeline.Run.agreed`, in each round's `agreed` and
    the record's `agreed_after`, scrubbed; also `agreed.json` beside the saved page), each of its texts read apart
    with the kinds the desk read it for (a terms page and a list's own label for a waiver alone): its heading, its
    choices, its words' first 4,000 characters and, past them, 300 either side of each such word. A box on a saved
    page holding the fake applicant's phone, email, zip, street, LinkedIn or full name where neither
    `autofill.resolve_field` nor its label puts it, and a stop whose page wasn't saved, are `::warning::` lines.
    Its values check reads each review page reached against the profile the check applied with (a job or school
    from or to a date the profile doesn't give, a degree of a level it doesn't have, another role's employer): a
    `::warning::` line each, never a failure; `nightly_summary.py --artifacts <folder>` prints them too. The pages the
    live check saves carry each box's value (a React form's boxes hold theirs as properties), never a password's.
    On the search check's machine, one `::warning::` line a job system whose postings came back without a title,
    a place or their text (the search check reads each as the desk reads a pasted link).
  - Compare a run with the previous one per employer. A changed outcome is the signal. The nightly's changes comment opens with
    **Went backwards** when an employer the last run took to its review page no longer gets there (the regression alarm),
    after **Bot checks up** when bot checks and CAPTCHAs stopped 5 employers or more, twice the last run's; it ends with
    **Form changed** (an employer still at its review page whose boxes there changed, on the same posting) and
    **Slower** (twice its usual time and 60 s or more, this run and the last), which the issue's body also says and
    which alone write no comment.
  - The nightly's compare job (`scripts/live_compare.py`) writes two issues: "Nightly live check" (label `live-check`,
    #54: the last run's tables, and a comment when an outcome changed) and "Nightly live trends" (label `live-trends`,
    never `live-check`: the last 60 runs' counts per check and median seconds, each employer's last 20 runs as letters,
    and the employers that flip, 3 changes or more in their last 10 runs). A check that didn't finish adds nothing to
    the history.
  - Run live checks from a worktree of their own (`git worktree add ../Jobs-live origin/main`): a branch
    switch or cherry-pick in the main checkout changes the scripts under a running check.
- The nightly's results: `uv run python scripts/nightly_summary.py` (counts per check, and the employers still back:
  at the review page in an earlier run, not in the last, with the date each last got there; and `desk_handled.yaml`'s
  drift from the last run's accounts check), `--check accounts`
  (one line per employer), `--changes` (the last run's changes, sorted: "look at" first, likely the desk's; then a site's or the
  rules'; then the better: by each stop's code, `pipeline.STOP_CODES`, which every `_pause` names and `why()`
  places; by the reason's words only in a comment from before the codes), `--tables` (Where It Stands' employer
  tables), `--artifacts <zip or folder> --companies "A,B"` (each employer's rounds, questions with their
  choices, and the page where it stopped). Use it instead of reading the issue's body or a run's logs.
  `--trend [N]` (from the trend issue: the last N runs, 14 by default, newest first: each check's reached/total and
  median seconds, then the employers that flip; `--trend-file` reads a saved copy). `--handled` leaves out the employers
  that flip in the accounts or pipeline check, one stderr line each (without the trend issue, a warning, and as before),
  and keeps one the file lists that the last run met only a bot check, a refused or failed search or the site's own "try again later" at (`refused_only`:
  Workday turning the check's machine away is no step back), a `kept:` stderr line each.
  A run's artifact downloads with the GitHub tools' artifact link and curl.
  `--timing <zip or folder>` gives each job system's time (middle, 90%) and the slowest employers; with
  `--against <an earlier run's>` (a week before: artifacts are kept 7 days), a system twice as slow says so.
  `--import-fixtures <zip or folder> [--companies "A,B"] [--replace]` copies the scrubbed pages a run
  stopped on into `tests/fixtures/live` (one already there stays unless replaced), so the offline tests
  check them; look each over before committing it (the repo is public). Each page comes with its
  `<name>.decision.json` (what the desk decided there: the page's kind, the button it would press, the
  CAPTCHA, security-question, account and job-search reads, each box's filled/asked/skipped and rule), and
  `test_live_fixtures.py::test_live_fixture_decides_the_same` decides it again offline, naming the page and the
  key that changed. `--replace` is how an intended change is accepted (a run's new capture of the page); for a
  page no run has captured again, `JOB_APPLY_REDECIDE=1` on that test writes its decisions again (look at the diff).
  `--digest` writes the nightly issue's "Needs a person" comment from a run's files, or nothing: the compare job
  (and the weekly probes' job) posts it only when an employer went backwards, a check didn't finish, one
  `desk_handled.yaml` lists was out of "all the way" for two runs, the test inbox refused its login or a probe found a
  desk failure. `--changes` reads the newest changes comment, past a digest posted after it.
- The nightly also runs the pipeline check on a Windows machine (the `windows check` job: the fake profile, no
  accounts, artifact `os-windows`); the run's summary says where Windows got less far than Linux
  (`nightly_summary.py --compare-platforms <live-pipeline> <os-windows>`). It isn't written to the issue. One
  employer less far on one night is a site's noise; the same one on several nights is the desk's on Windows.
  By hand: run the live-nightly workflow with `checks` set to `windows` (and `companies` for a few).
- A probe of a few employers on GitHub (where the test identity's secrets are): run the live-nightly
  workflow by hand with `companies` (and `checks`, e.g. `accounts`). It runs only those, in a few minutes,
  and isn't compared or written to the issue: read its artifacts with `nightly_summary.py --artifacts`.
- The weekly probes (`scripts/live_probes.py`: the live-nightly workflow on Sundays, or by hand with `checks: probes`),
  as the test identity: the password reset at two Workday tenants (pass 1 saves a password derived from the real one,
  which the site refuses and the desk resets it to; pass 2 resets it back) and a tailored resume in the job's folder
  (the review page must show it). Read them with `nightly_summary.py --probes <zip or folder>`.
  - A failed reset pass 2 may leave a tenant on the derived password; the nightly's own reset puts it back (KLA, Oct 18).
- Never wait on the nightly's schedule: GitHub starts it hours late. After each release, run the live-nightly
  workflow by hand with no inputs (a full run, about 15 minutes; it's compared and written to the issue).
  The workflow queues runs, never two at once (one inbox). A routine dispatches the daily run instead of the
  schedule; a scheduled run that comes within 12 hours of a full run skips itself.
- Plugin manifests: `claude plugin validate --strict .`, plus the same for each plugin folder.
- The plugin as a person installs it: `uv run --no-project python scripts/mcp_handshake.py --install --doctor`
  (CI's `install and start` jobs): installs it with the claude CLI in a temporary home, starts its MCP server as
  `.mcp.json` says and lists its tools, then runs the doctor. Without `--install` it checks this checkout's folder.


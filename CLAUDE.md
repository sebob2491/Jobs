# Notes for Claude sessions on this repo

This is a Claude Code plugin marketplace (`sebob-jobs`, `.claude-plugin/marketplace.json`)
with two plugins:
- `plugins/job-apply`: finds jobs and fills applications in a real browser (the Job Desk).
- `plugins/dev-kit`: development practices for any project (read its
  `skills/practices/SKILL.md`; they apply here too).

The repo is public: never put anything personal in it (names, addresses, emails,
accounts, a person's education or job search). Pages captured from real sites go through
the scrubber (`python -m job_apply.fixtures`) before they become test fixtures.

## Where the rest is (read the part you need, not the whole)

- `docs/RULES.md`: the rules below, whole and word for word. **Before you design, change or review anything a rule
  below touches, read that rule's section there whole** (`awk '/^- \*\*Autopilot/{p=1;print;next} /^- \*\*/{p=0} p' docs/RULES.md`
  prints one). The short lines here only say which to read; where they seem to differ, RULES.md is right.
- `docs/LAYOUT.md`: what each file is for and what it must keep doing. Grep it for a file before changing that file.
- `docs/RUNNING.md`: tests, CI, the nightly and its summaries, probes, evals. Grep it for the script or check.

The main parts, in `plugins/job-apply/server/src/job_apply`: `pipeline*.py` (drives an application), `desk.py` and
`static/desk.html` (the page), `autofill.py` (answers), `review_check.py` and `pipeline_sending.py` (what holds a send),
`never.py` (what is never agreed to), `search.py` and `recommend.py` (finding and ranking), `browser*.py` and `formjs.py`
(the browser and the form reader), `config.py` (profile, settings, secrets), `server.py` (Claude's tools). Lists and
questions: `plugins/job-apply/data`. Skills: `plugins/job-apply/skills`.

Tests, from `plugins/job-apply/server`: `uv run python scripts/dev_test.py` (what your change touches; `--deep`, `--all`),
or `JOB_APPLY_CHROMIUM_PATH=/opt/pw-browsers/chromium uv run pytest -q -n 4 <files>`. Then `uv run ruff check .`,
`uv run mypy src/job_apply` and `uv run mypy scripts`. Live checks run from merged code only, never submit, and never
two at once.

## Development practices

The dev-kit's practices (`plugins/dev-kit/skills/practices/SKILL.md`) apply here: a failing test first for every
fix, tests in parallel, CI with required checks and auto-merge, a review pass, nothing personal in the repo. Where
this file says otherwise, it wins.

## Shipping a change

1. Work on the session's designated branch. Every fix gets a test that fails on the old
   code: prove it by stashing `src/`.
2. Bump `plugins/<plugin>/.claude-plugin/plugin.json`'s `version` for every change people
   would notice. Without a bump, their app doesn't update. If the last full nightly is newer than
   `data/desk_handled.yaml`'s `as_of`, refresh it (`scripts/nightly_summary.py --handled`) in the same PR.
   A change to `data/desk_handled.yaml` alone reaches people through the data pack within a day of its merge; it needs
   no version bump. Nor does a data-only change that only adds an employer (on a job system's shared domain where no
   password is typed, under a name no installed employer has) or a town (`datapack.check_files`); every change to an
   existing employer or town, and every change to the common questions (`data/question_bank.yaml`), needs one.
3. Open a PR to `main` and fix what a review finds: a read-only review (an agent told not to edit) for a
   change to how the desk fills, clicks or decides; none for tests, docs or the live check's scripts.
   Two or three related fixes go in one version and one PR. Open it as soon as the change is built, so GitHub's
   checks and the review go on at the same time, and what both find is fixed in one push.
4. Turn on auto-merge (squash), but never before a review the change needs has said READY.
5. `main` has a ruleset requiring the `server (Python 3.10)`, `server (Python 3.13)` and
   `plugin manifests` checks, so the PR merges itself when they pass. There's no need to
   watch it.
6. After the merge, restart the working branch from `main`.
7. Tell the owner the version and how to update:
   `claude plugin marketplace update sebob-jobs`, then
   `claude plugin update job-apply@sebob-jobs`, then restart the app.

### Shipping it for fewer tokens (the owner's ask, Dec 31)

Measured over Dec 30 and 31: agents were three quarters of the use, and three quarters of what they stored was the same
words stored again after a wait of more than 5 minutes. No test, check or review is left out for any of this.

- Build with the `desk-builder` agent and review with `desk-reviewer` (`.claude/agents`): they start with only the tools
  they need. An agent never lets one command run past 4 minutes (longer ones go in the background, looked at every 4
  minutes or less), prints little, and gets one part of the work. A new part goes to a new agent, with the report of the
  last one, not to one that has read 150,000 tokens.
- One review of the whole change, then one look at the fixes. A small fix that a test proves needs no third.
- `python3 plugins/job-apply/server/scripts/ship.py wait <PR>`, in the background, says once how GitHub's checks ended
  and which tests failed. With it running, don't subscribe to the PR's events: each one costs the whole conversation.
- `ship.py release <PR> --reviewed --message <file>` merges the commit looked at with every check passed (the Windows
  ones too), restarts the branch and waits for the Release. It refuses otherwise, and says why.
- Measured Jan 1: helpers were over four fifths of the use, and each grew to 200,000 to 365,000 tokens, every step paying for
  all of it again. So an agent commits, reports and stops at about 120 calls or 150,000 tokens, whichever comes first, and a fresh one
  goes on from its report. A brief names the files and functions to read; nobody reads a file of over 600 lines whole.
- After a release, start the next piece in a new session or after `/compact`, from the brief and the report.

## Rules the product keeps (don't weaken them)

Each is binding as `docs/RULES.md` words it, exceptions and limits included. In a line each:

- **Submitting:** only on the person's Submit, or with "Submit for me" on and nothing found to look at. LinkedIn and
  Indeed are always the person's. Practice mode and the live check never send. No press that may send is made twice.
- **Autopilot:** off unless the person turns it on, never Claude; its caps, its first one checked, its stops.
- **Looking on Indeed:** only a desk request's titles and town, searches alone, nothing applied or changed there.
- **Bot checks:** never got around, CAPTCHAs never solved; the desk pauses for the person.
- **Quiet browser and one wall:** no window raised by itself; one check at a time per employer.
- **Cookie banners:** declined or left, unless the person turned on `accept_cookies`.
- **Notices and attestations:** what `accept_notices` covers; never a sign-up, a legal waiver, or a name that signs one.
- **Saying No to a sign-up:** the one answer that is neither the profile's nor the person's, and only a No.
- **Accounts:** only with `manage_accounts`; what may be ticked; the live test identity's exceptions.
- **Passwords:** each only on its own system's sites; never asked for in chat, logged or shown to Claude; the inbox is
  read only for the job's own codes and links.
- **See what was sent:** the picture only when the person presses for it, never to Claude.
- **Updating:** only this repository's own Release, checked by checksum; list updates are data, never code or rules.
- **Settings on the page:** only the keys in its table.
- **Answers come only from the profile or the person.** Never overstate; never the person's details in another's box.
- **Remembered answers:** stay where they were given; never an ID number, a waiver or an agreement.
- **Learning from the person:** one step button's words, at the same employer's same page.
- **Carrying on by itself:** only watches; never past a check or onto a Submit.
- **Suggested answers:** a model sees questions' words only, and never writes an answer.
- **Remembering a fix:** offered only for the listed ordinary questions, kept only on the person's Yes.

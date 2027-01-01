# The rest of the page

- **Home** is what to do now: four tiles, then what waits for the user as one yellow strip right above **Needs you**
  (the job holding the queue, with Show in browser; one line saying what waits: jobs with questions, other jobs, bot
  checks, applications to submit, with **Start**; resumes to tailor), then **Needs you**, **Ready to submit** and **Done this visit** beside **Working on** (each
  running job's step: Opened, Account, Form, Review) and **This week**. On any other page the strip is one yellow
  line with a Go to Home link (a round that is on keeps its own line there). **Getting started** (seven lines for a
  new person, gone once the profile, the search, a first search and a first application are done) folds to one line
  ("4 setup steps left." and Show) while anything waits; the user's own Show or Show less is kept. A new person's Home
  shows only Getting started, its next step in the primary colour, until a first job is tried.
  Each job is a row that opens (its chevron); its card has one main button (the one that moves it on: Save and carry
  on on a questions card, Submit on a ready one, Show in browser on a sign-in or bot check), at most one next to it, and
  the rest (Later, Skip job, I submitted it myself, Cover letter, Report a problem) under its **More** menu, except a button the card's own words name ("press Report a problem"),
  which is always in view; a list of four or more starts closed. **Start** (in the yellow strip, which first says what waits)
  takes the user through Needs you one job at a time, then the bot checks, then each review page (Next leaves one for
  later, Stop ends it all), and ends with a short summary ("Done: 2 sent, 1 marked as submitted, 1 still needs you.":
  sent is what the user sent with the desk's Submit, marked what they said they submitted themselves). Before the
  review pages it stops on a hand-over line ("That's the questions and bot checks. 3 to submit next: the desk shows you
  each review page.") with **Go on** and **Stop**: no review page comes up until the user presses Go on (Start pressed
  with only review pages waiting opens them at once). It never sends anything itself: an application goes only on the
  user's own press of Submit, as in the review round.
- **A desk run on its own** (the Start menu's Job Desk) is linked to you once you call `open_job_desk`: its emailed
  codes and Indeed request are yours to answer ([gmail.md](gmail.md), [indeed.md](indeed.md)). The rest that needs Claude it doesn't offer: no
  Tailor my resume (no job ever waits for a resume there), no Prep me or Follow up, and its messages say what to
  do on the page. An application's status is set by hand there: **Change status** (the ⋯ at the end of an
  Applications row: Applied, Interviewing, Offer, Rejected, Withdrawn), for a job already sent.
- **How long it runs.** The desk keeps running while Claude Code is open. Without Claude, the user can run
  `uv run --project <plugin>/server job-apply-desk` (the path is `plugin_root` in
  `setup_status`).
- **Applications** (its own page in the side menu) lists each job sent in, or filled
  and waiting on its review page, newest first, with where it stands in the tracker and
  when the employer last wrote ("Heard 2026-10-03: confirmation", with the email's
  one-line summary as its tooltip; "No reply yet" before any). A bar over it groups them:
  **Waiting** (nothing heard yet), **Heard back** (a confirmation, an assessment or another
  email, and nothing further), **Interviews** (interviewing or an offer) and **Closed**
  (rejected or withdrawn); the group picked is kept in that browser.
  - One applied to `settings.follow_up_days` days ago (10 unless the profile says; **Remind me to follow up**, Settings, Job search) with
    no email logged, not even a confirmation, says the day its follow-up became due, with
    **Follow up**: like Prep me, it copies a request for the user to paste to you ("Draft a
    follow-up email for job 12, Technician at Example Fab (use track-responses)"). When it's
    pasted, draft a polite follow-up email for it, as a Gmail draft only (see the
    track-responses skill).
  - An interview's row (or one whose newest email is an assessment) has **Prep me**. The
    page can't reach Claude, so it copies a request for the user to paste to you ("Prep
    me for my interview: job 12, Technician at Example Fab (use interview-prep)"). When
    it's pasted, run the interview-prep skill for that job.
  - The emails are the ones the track-responses skill logged, read through the Gmail
    connector with `email_tracking` on (**Let Claude look for replies in my email**, Settings, Job search): never with the desk's email app password.
- **Common questions** (a card, while any are unanswered) asks the questions most
  applications ask that the profile doesn't answer (`data/question_bank.yaml`): the six
  most asked (each entry's `seen`; for hourly work what its forms ask first), with **More, asked less often** for the
  rest and the background questions. Answered once, each goes to `answers.yaml` and fills that question at every employer from then on;
  **Your answers** under it shows the ones given. Claude can ask them in chat too
  (`common_questions`, as setup does). Below it on the same page (Your answers, in the side menu),
  **Answers the desk remembers** lists each answer remembered from a job's card, with **Change**
  and **Forget** (an ID shows as dots until **Show**).
- **History.** Each line of a job's log on the desk shows the time it was logged (the computer's own clock). Each time
  the desk is done with a job for now (at its review page, sent by the desk, stopped for the user with the kind of stop,
  failed, skipped, cut short by the desk stopping, or marked as applied: the user's I submitted it myself, or found applied
  already), it writes a line in `~/.job-apply/runs.jsonl`: the job, its site, when the pass began and ended and its
  minutes, how it ended and why (the desk's own words, with answers, codes and passwords kept out as far as it can
  tell), the steps it went through, how many times the desk's rounds took the user to it and they pressed Carry on, and
  Jobs at once. **This week** (in the header) sums up the last 7 days: jobs filled to their review page, sent by the
  desk and marked as applied, the stops for the user by kind, failed and skipped, the time with the desk in all and a
  job's median (waits for sites and the inbox included, and jobs filled at once overlap), the employers it stopped at
  most, and the latest lines. For "how did this week go?", call `desk_history()` (`days=` for another span); the desk
  needn't be open.
- **Safety** (**See everything the desk may and may not do**, under Settings, Applying) opens a read-only window listing each setting that decides what
  the desk does in the user's name, its value now and what that means for them, with where to
  change it (a link to its Settings panel): practice mode (`submit_mode`), Submit for me, LinkedIn and Indeed (always the
  user's Submit), `accept_notices`, `manage_accounts`, `accept_cookies`, `email_codes` and
  the email app password's limits, `email_tracking`, Jobs at once, Troubleshooting, bot
  checks (always the user's) and passwords. It's worked out from the same settings the desk
  acts on, so when the user asks "what will the desk do for me?", point them there.
- **Two people on one computer**: each has a desk of their own, in its own window, over their own folder. With two,
  "For <name>" stands under the page's name, and pressing it lists the people: choosing one opens their desk, and this
  one goes on with its jobs. Someone is added there or in Settings, Updates and about (**Add a person**): their desk
  starts at setup, with nothing of anyone else's. Both can fill at once. **Update now** waits until the other person's
  desk is closed, or done filling. Starting at sign-in is the first person's desk alone.
- **A newer version**: the desk looks at the plugin's published version when it starts and
  every few hours, and says when a newer one is out: the user presses **Update now** under
  Settings, Updates and about (or, in a copy inside Claude, runs the two update commands, then
  restarts the Claude app). Best done between runs. `JOB_APPLY_NO_UPDATE_CHECK=1` turns the look off.
- **Troubleshooting** (Settings, Applying, under For fixing the desk) is for getting the desk going at more employers: Find jobs
  searches every list's employers (the user's own lists, and the HR list too), only the
  openings where the desk doesn't go all the way yet show, whatever their fit, every one is
  tried, and nothing is submitted while it's on (the header says so; the desk still makes
  accounts and fills each step, which the sites keep). Turned off, the desk applies for real.
  In it, the box at the top of the list ticks one opening per employer (the best fit): the others
  there most likely stop at the same place.

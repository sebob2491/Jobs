# When a job or the desk stops: errors, restarts, notes

- **The site's own passing errors** (its web server's error page, Workday's "Something went wrong" again after the
  desk's reload, "try again later", a page that never loaded or came up blank): the job is tried again by itself three
  times, opened afresh in its own tab each time: about 20 minutes later, about 2 hours after that, and about 20 hours
  after that or a minute after the desk next starts, whichever comes first (the queue file keeps the count). A try
  that gets further than the step the site refused starts the count again, once a job. Its card says when, and that there's nothing to do, with
  **Try now** as its main button (Carry on is under More, unless the card's words say to press it); Pause queue holds the try, and Skip, I submitted it myself, Submit and Carry on end it. If that
  tab changed since (another page, boxes filled in, a page drawn), a tab was opened on the site, or it was closed, the
  try is called off and the card says why (where the tab says it went in, I submitted it myself comes first). A try
  the desk made by itself never sends by itself: even with Submit for me on, it stops on the review page for the
  user's Submit, saying to check it didn't go in meanwhile, and Claude's submit_application presses nothing for it
  without user_confirmed. After the last try the card says plainly that the employer's site has refused 3 tries since
  the first, and may be turning away the desk's browser: Report a problem first, then Open the posting (in the user's
  own browser), I submitted it myself, Skip job and Try again. The desk tries one job at an employer at a time, at
  least 20 minutes apart (its other jobs there wait their turn, after a restart too), and a job makes 6 tries by
  itself at most in all. Once one job's card says so, the employer's other jobs waiting on a try get no more in that
  run of the desk: their card says at once that the site refused the desk on another job too. Never for a site that
  turned the browser away or couldn't be reached (a page that came with HTTP 403 or 429, a call the page made to its
  own site that came back 429, or a "try again later" that says it's a block), a rate limit, a bot check or CAPTCHA, a stop on a
  sign-in's, an account's or an emailed code's step or right after an email step (one on the application's steps after
  a sign-in is tried again), a question, a notice or a Submit, nor once the user pressed Carry on for the job.
- **A restart** (of the Claude app, a crash, a plugin update) doesn't lose the queue. The desk keeps it in
  `~/.job-apply/desk-queue.json` (each job's number and where it was: nothing the user typed or a page said). Once
  it's open again, the jobs it hadn't begun are back in the queue in their order, **paused** (one waiting for a
  tailored resume waits for it again): a notice at the top says how many, how many of them Submit for me will send once
  they're filled (only if it's still on, and nothing on them needs a look from the user), and how old the queue is past a week; nothing starts until the user
  presses **Carry on with the queue**. A job it had begun (under way, or waiting on the user) isn't queued again by itself, since
  the user may have sent it on the site: its card says the desk restarted before the application was finished, with
  **I submitted it myself**, **Carry on** (filled again from the start up to its review page, never sent) and **Skip
  job**. A Submit the user pressed before the restart was never sent: that card says so. One whose Submit was being
  pressed, or was pressed with no confirmation, may have gone in: its card asks the user to check (**I submitted it myself**,
  or **Carry on**, which sends nothing). One applied to or skipped meanwhile is left out. A desk page left open doesn't
  reconnect (its key is new at each start): open the desk again (`open_job_desk`). Two Claude sessions share one desk:
  the second's `open_job_desk` opens the first's window (`already_open`) and starts none. A folder that allows no
  lock (some network drives) keeps no queue, and the desk says so.
- **Notes (N)** (on the Help page, once there are any) collects the notes the desk takes by
  itself whenever a job stops on something it most likely got wrong: stuck, a sign-in, a
  Submit that didn't go through or showed no confirmation, or an answer that didn't go in
  (not bot checks, CAPTCHAs, emailed codes or questions the profile doesn't answer). The
  user files them all at once: **File on GitHub** opens one issue with them, **Copy all**
  copies the whole text, and **Clear** removes them once filed. A note holds no answers and
  says the employer by its job system rather than its name. **Report a problem** on a job's
  card stays for one job: a fuller report, with the employer and the pages the desk saved
  (the page the job stopped on among them). Its box **Don't say which job it was** (for
  Claude, `report_problem(job_id, anonymous=True)`) makes it again with only the job system
  and where it stopped: no employer (by any name a page gives it, its parent group's too), job
  title, place, address or requisition number in the issue or the saved pages. Offer it when the user would rather not show which job they applied for.

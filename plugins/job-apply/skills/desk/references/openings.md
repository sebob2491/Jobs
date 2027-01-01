# Openings: finding, sorting and picking jobs

- **Find jobs** searches every employer's career site for the profile's
  `preferences.titles` in its `preferences.locations` (or home state). It ranks each
  opening, with plain reasons and concerns under it: a degree requirement the user's
  education doesn't meet, senior titles, clearances, export control, travel. Pressing a
  score (or pointing at it) shows how it adds up, from the ranking's own parts ("start 50 ·
  title matches +25 · posted this week +10 · in Phoenix +5 = 90").
  Openings first saved since the user's last visit (the desk keeps when they last looked
  at the page, `last_seen` in `desk.json`, and the look before this visit; a look 30 minutes
  after the last begins a new visit) carry a **New** mark all visit long, and make the bar's
  **New** group. **Not interested** (the ✕ at the end of an opening's row) hides it, with an
  optional reason (Title, Company, Location, Pay, Other), kept in the tracker: it's never
  queued, by Apply or otherwise, until its **Undo** (in the word at the foot of the window, or
  by its row under the **Not interested** tab). For Company, that employer's other openings
  score 10 lower ("you said not interested in Acme −10"). It isn't offered on a job the desk
  has a card for (Skip job is for those) or one sent in. The mark is the job's, whichever
  site its posting is read from (Indeed's, or the employer's once they're one job).
  `list_jobs` and `get_job` say `not_interested: true` with the reason, `open_application`
  warns, and `submit_application` presses nothing for it without `user_confirmed`: ask the
  user before applying to one.
  It searches only when pressed. **Search by itself every 12 hours** (Settings, Job search;
  off unless the user turns it on) also searches when the openings are
  over 12 hours old, but not while the queue is paused. While a search runs, the header
  says so (by itself, or pressed) with **Stop search** beside it: the search ends and the
  openings found before it stay.
- **Only where the desk goes all the way** shows only openings at employers where the
  plugin's live check took a test applicant to the review page (a chip marks them in
  the list either way). Bot checks, CAPTCHAs and steps it can't do yet are elsewhere.
  Each of the Openings head's switches that's on is said in a muted line under the head.
- **The bar over the openings** (once any job has been tried) shows them by where they
  stand, each with its count: Not started, Working, Bot checks (with **Solve them**, the
  round that brings each up for the user), Questions and sign-ins, Stuck (the desk couldn't get past
  something: its Notes, or each card's Report a problem, are for Claude to fix), Ready and
  Done. A group picked hides the others, and nothing hidden is ticked or applied to.
- **What and where** (the header's button on Openings and Applications, which reads "What and where:" and the titles and places searched now; and Change under Settings, Job search)
  opens a window with the job titles Find jobs looks for (typed, or picked from its ideas
  for IT, equipment and HR work; the first four are searched), the places it looks in (a
  city and state each) and the plugin's employer lists it searches. Saving it finds jobs
  again; Claude's `search_area` tool changes the same.
- **Jobs from elsewhere.** Jobs from Indeed or LinkedIn (via the `find-jobs` skill) that are saved with
  `add_job` or `ingest_job` appear in the desk's list too, ranked the same way. The
  user can also paste job links into the box above the list. The desk reads each
  posting (LinkedIn and Indeed in a background browser tab) and ticks it for Apply. Indeed
  openings you find for the desk's own request are different: see [indeed.md](indeed.md).
- **A morning check.** Offer it once: "each morning: search, then whats_new". Search
  first (the desk's Find jobs, its Search by itself every 12 hours, or the find-jobs
  skill), then call `whats_new()`: the openings first saved since its last call (or
  `since="2026-10-17"`, `"12h"`), best score first, with a `summary` to show as it is. It
  never searches by itself. With the user's go-ahead, this can be a scheduled task.

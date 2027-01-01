# Applying: what the desk does with a job

- **Apply** (the bar that shows on Openings once a job is ticked: "Apply to 3 jobs") works through the picked jobs in the desk's browser window, two at a
  time by default, each in its own tab. Two or more picked together go the likeliest to go
  all the way first (the page says so once): employers in `data/desk_handled.yaml`, then job
  systems most of whose listed employers are there (Workday, say), then the rest, and last
  LinkedIn's and Indeed's (their Submit is the user's) and employers where the desk's own
  history met bot checks more often than it reached the review page. Each group keeps the
  user's order; one started alone, or a Carry on, isn't moved. It clicks through Apply, autofills every page, adds
  Workday's work and education blocks, and stops at each review page. Before they go, it says what will stop
  them: a job system with no saved password, no email app password for sites that email a
  code, in a window whose default button is **See to these
  first** (it takes the user to the card for the first one: the Accounts and passwords panel under
  Settings with that job system's row open; Enter never applies); **Apply anyway** goes ahead. Once a visit the window
  also asks the (at most four) common questions asked most and not answered yet: Apply keeps what was picked, then
  queues, and its link leads to the rest on Your answers.
  A posting the site says has closed or been filled is skipped by itself (its card quotes
  the site; Undo puts it back). A saved draft's **Continue Application** is the way in
  when it's the page's only one and the draft is this job's. Its answers are checked
  against the profile (never the person's own written words, self-identification or
  how-heard answers), and a draft the desk changed waits on its review page, even with
  Submit for me on, its card listing each change. A page that loads blank is loaded
  again up to twice before the person is asked.
- **Submit** sends one application. **Submit for me** (in the apply bar, and under Settings, Applying) sends every application that
  needs nothing, and stays off until the user turns it on. LinkedIn and Indeed are
  always submitted by the user. It sends one only when every required answer came from the profile or the user (or is
  the desk's No to a sign-up) and hasn't changed since, their name is on it, and their resume where it asks for one, the
  jobs, schools, dates and degrees its review page shows are the profile's, it agrees to nothing the desk never agrees
  to, and the desk saw every page of it; any other, and one begun before the desk restarted, waits for the user's own
  Submit, with what to look at listed on its card.
  Where the user types in the application, clicks in one of its boxes, or clicks anywhere on a page once the desk has
  filled it, the desk waits until they have been still for 5 seconds, then looks the page over again before it goes on or
  sends (a click elsewhere while it is still filling isn't waited for); where they press the page's button themselves
  (Continue or Submit), the desk doesn't press it too, and if it may have sent it, the card asks them to check.
  Where a step's button, or a Submit that showed no confirmation, may have sent the application, whoever pressed it, the desk never presses another job's Apply on
  the page after it, nor fills in another job's form it led to: the card asks the user to check whether it went in. If
  it didn't, they open this job's form in the desk's browser window and press Carry on; its Submit is then theirs.
- **May never have reached the employer** (a notice on Home, and `may_never_have_reached_them` in `list_jobs`): versions
  before 0.4.81 could press a posting's own button and record it as sent. Each one named has **Apply again** and **It
  went in**, both the user's to press: an email from the employer confirming the application means it went in.
- **What went in** (a panel on each Ready card, and on a stopped job's card, closed until
  opened) lists what the desk put into that application: each question's answer by page
  (a long one cut short), the files put up by name, the notices, terms and attestations it
  agreed to, an account it made, and the optional questions it left empty. The user checks
  the answers there instead of reading every review page again. It never shows a password,
  an emailed code or a security answer, and it's on the desk page only (never in the job's
  log, a note or a problem report).
- **Jobs at once** (1 to 5, Settings, Applying; `settings.jobs_at_once` in profile.yaml,
  default 2) is how many applications the desk fills at the same time, each in its own tab.
  Never two at one employer's site or job-system tenant; one at a time signs in, makes an
  account, resets a password or waits on an emailed code (the inbox is one); unless **Keep other jobs going while one waits for
  me** is on (under it: for a desk left to go through the list, each sign-in, or emailed code only
  the user can read, then waits on its card as after Later, and no other job at its site starts;
  a code the desk reads itself, from the inbox or through Claude's Gmail, still holds the queue
  while it's looked for, so it never goes to another job), while a sign-in
  or code needs the user, or they're in one of the desk's rounds, no new job starts (those under
  way go on in their own tabs) and no other tab comes to the front; a Submit they press goes
  beside the jobs under way. **Working on** shows each job under way. 1 fills them one after another, as before. The desk's choice is kept in
  `desk.json` until profile.yaml's setting is changed.
- **Skip job** takes a job out of the queue and closes its tabs (its windows too, never another job's); it's never applied to until
  **Undo** (on its card under Done this visit, or by its row in the list) puts it back where it
  was, with the tracker's status from before: back in the queue (opened again from the start), or
  in the list unticked if the desk hadn't begun it. Undo sends nothing: the job stops at its review page.
- **Pause queue** (in the queue's card at the foot of the side menu, while jobs are queued or running) lets the jobs under way finish their pass and
  starts no other until **Carry on with the queue**. A Submit the user presses still goes, and jobs waiting on them are still
  watched. A paused queue stays paused after a restart. To stop the queue, never close the desk's browser window: that
  breaks the job in progress (it says so, and its **Carry on** opens the application again).
- **Clear the queue** (in the same card, and on the notice of jobs back after a restart) asks first, then takes
  out every job the desk hasn't begun (waiting its turn, or held for a tailored resume or a first cover letter's say),
  never skipped: back in the openings, to apply to again. A job begun keeps its card, one the user carried on with stays
  queued, and a Submit they pressed goes on. The pause that came with a restart ends with it; their own Pause queue
  stays. To search again with a queue waiting, Find jobs works anyway: only the 12-hourly search waits for the queue.

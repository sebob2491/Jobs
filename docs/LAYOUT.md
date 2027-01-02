# Where things are

Moved here from CLAUDE.md word for word. Read the lines of the files you are about to change (grep the file's name).

## Layout (job-apply)

- `server/src/job_apply/`: the MCP server (`server.py`, Claude's tools) and its parts:
  - `pipeline.py`: the Job Desk's application driver, with its accounts, mail and filling parts in `pipeline_accounts.py`,
    `pipeline_mail.py` and `pipeline_filling.py` (mixins that read pipeline's names as `pipeline.X`). It closes tabs it is done with: submitted jobs but the newest 3 (`_close_done_tabs`), and of jobs
    stopped for the person all but the newest 8, where nothing of theirs or in progress is in them (`_put_away_tabs`,
    RULES.md, "Tabs put away"; the card says so, and Carry on opens the job again);
  - `desk.py` and `static/desk.html`: the Job Desk page;
  - `desk_open.py`: what `job-apply-desk` runs: a desk already running is asked to open its window (with config and the
    window alone imported); otherwise it loads `desk.py` and serves one;
  - `desk_link.py`: one desk whoever opened it: a Claude process with no desk of its own finds this folder's running one
    (its watch file, 127.0.0.1 alone) and hands it the tools named in `LINKED` (`POST /api/claude`); `open_job_desk` has it
    open its window (`POST /api/window/open`), and the page's key and any address holding it never reach Claude: the
    watch file holds a second key, which only the routes asked from there take (`Desk._allowed`'s `link`; another
    refuses it unless it says so). Of two started at once one has the turn (`Turn`, `desk_starting.json`), and the
    other opens that one's window; while that desk has its browser open or a job
    going, no other process starts one on its profile (`browser_taken`, asked in `BrowserSession._launch`);
  - `hand_over.py`: Claude's `desk_apply` and `desk_jobs`, run in the desk's own process: a job handed over is the
    person's own, queued with its Submit theirs whatever "Submit for me" says, one the desk has a card for is left as it
    is, and what is told of a card is never an answer, a code or its log;
  - `window.py`: the desk's own window: the person's Edge or Chrome started with the page's address and a size and
    nothing else (never the browser the desk fills forms in; `settings.desk_window: tab` opens a tab instead);
  - `autofill.py`: answers from the profile; a high school's field of study is its own kind of remembered answer
    (`study` in `answers.yaml`), a field of study goes by the school its block shows (`with_schools`), and a card's own "Suggested: No" (`suggested_no`) is only ever pressed by the person;
  - `limited.py`: how long a server that answered "too many requests" is left alone (Workday by its numbered server,
    others by exact host; 30 minutes, 2 hours, 6 hours, then the person, for 7 days), kept in `limited-sites.json`; the Applier
    holds queued jobs by it (`_held_limited`, `_note_limit`; after the last hold each gets a
    `server_limit` card: `_left_to_the_person`, which ends a restart's own pause once none of its jobs is held; Carry
    on for the limited job, `_open_after_limit`, opens its page afresh only in a tab for certain as the stop left it,
    and never where an email, an account or a send may have gone as the limit was met: `Run.limit_*`), reads only what came during the pass (`browser_tabs.status_at`, `answered_at`,
    `loaded_since`) and autopilot takes none there (`server_held`);
  - `never.py`: what the desk never agrees to, ticks or presses for the person (one list, every path);
  - `review_check.py`: what holds an application back from "Submit for me" (the rules alone, no browser; the live
    check's values audit reads its review pages with the same ones), and `pipeline_sending.py`: the desk's look over
    each page and the review page with them;
  - `browser.py` and `formjs.py`: the browser and the form reader; the browser's tabs, menus, dates, uploads and
    blocks are in `browser_tabs.py`, `browser_menus.py`, `browser_dates.py`, `browser_uploads.py`, `browser_blocks.py`,
    practice mode's lock on a send in `browser_lock.py`, and the person's own keys and presses in a page about to be
    sent in `browser_hands.py`. A tab that answers no script for a whole `READ_TIMEOUT` is read with
    `HUNG_READ_TIMEOUT` until it answers or goes elsewhere (only the main frame's read finds it so, never an embed's).
    `Applier._page_hung` reads the page once more with the whole wait first; a press of the person's that may have
    sent it (or one that can't be known, with a form up) is asked about; and only a tab the pass opened itself, with no
    form filled and nothing of the person's in it, is replaced, once a pass (a GET; the job's own address after a
    sign-in's form, never after a press that may have sent it). Every other tab is kept, and said (`page_hung`);
  - `config.py`: paths, the profile, settings and secrets (and `live_test_identity`). `expand` never gives a file in
    another person's desk folder (`~/.job-apply...` with a profile, or any folder above the file with a `profile.yaml`
    and an `applications` folder): from any other folder the template's own resume line alone is read as that folder's
    `resume.pdf`; every other such path is missing, and said as "in another desk's folder", never as a path;
  - `systems.py`: the job systems' names, domains, password domains and mail domains, one table (standard library only,
    nothing a person writes reaches it); `ats.py`, `pipeline.PASSWORD_SITES`, `mailbox.ATS_MAIL_DOMAINS`,
    `config.DESK_PASSWORDS` and `desk.SYSTEM_NAMES` are views of it;
  - `ats.py`: which job system a link is; `postings.py`: a posting read into a record;
  - `search.py`: employer job searches (an hourly list's employers once by place, kept by every title, nearest home first,
    their requests paced, and the postings read after a search, one pace a site for the process: `HOURLY_LISTS`,
    `by_place`, `pace`; a Workday data centre that answered 429 rests and is then paced, for every employer on it:
    `rest_workday`, `resting_long`, and a data centre is sent 4 requests at once at most, each one's turn taken before
    its place among them: `centre_place`; that one answer is kept six hours in `by_place_kept.json`, never with
    `JOB_APPLY_NEVER_SUBMIT=1`: `_Keep`;
    a connection that fails is tried twice, 5 s each; employers answer as they come (`Watch`, `watched`: what the desk
    merges into its list at most once a second, `desk._AsTheyCome`), those with a match last time asked first; the
    boards only the browser reads run beside the others, 3 tabs at most, one while a job is going, one page at a time
    for a portal (`server._Tabs`; UKG's and Paycom's portal is the host); `recommend.py` reads postings meanwhile: each employer's best as it answers, never on
    a data centre still being searched, the rest by score once all have (`_Reading`); an employer whose search
    failed keeps its openings for 7 days, "as of" that day, read again at its job's turn, before the desk opens it, at
    the site's pace and 10 seconds at most (`keep_last`, `Desk.still_posted`), only where a plain read of that same
    address gave the posting before (`read_plain`); one its site says is gone (a 404; a page that has lost the Apply
    it had at the search, `Posting.seen`, and says it's filled) is skipped and taken off the list; one whose address now
    opens another job's page or another title, whose page has only another job's Apply (`postings.moved`, `own_apply`),
    or that now asks what the person lacks, waits for their Carry on on a card, `posting_changed`, kept with the job
    through a search or a restart; no words count while its own Apply is there; nothing read there changes where the
    job is applied to;
    a site that refuses (401, 403, 429, a bot check) isn't sent the other titles, nor asked for any of its postings
    (`Watch.refused`), nor again at its jobs' turn within the hour;
    a site is asked for less: a Workday place filter whose values name the state is found once and kept a week
    (`_Facts`, `site_facts.json`; looked up again when every title finds nothing under it; a list of towns is looked up
    each search, and a site with nothing in the area is
    asked by title, each answer listing its places), and a site it counts few openings at (`WORKDAY_WHOLE` a title
    asked) is read once with no title, matched here; an hourly employer's Oracle site is asked by distance from the home town, else for the state, 200 a
    page (8 pages; of a site with more, the newest 400 there; with no distance set and no way to read the whole state,
    what is within 100 miles of home as well; and the titles too where all that is fewer than are kept), and its
    Eightfold site is sent the state; any other employer's
    Oracle or Eightfold site is asked for each title without the place first, which also gives the remote and
    country-wide openings, and by place only where a title finds more than one answer holds (Oracle's 200;
    Eightfold's `EIGHTFOLD_WHOLE`, and only once a read of that title's pages this week showed that each opening names
    its state), never in more requests than the titles alone took before; an Eightfold site that ignores the state is
    then read without it for the first title only; four titles, across the kinds of work
    (`alternatives`), where a site must be asked by title; read by place, an employer that isn't hourly keeps title
    matches, then near titles, then the rest; posting texts are kept 7 days (`postings_kept/`, `recommend._Postings`;
    never with `JOB_APPLY_NEVER_SUBMIT=1`) and one is read again at its job's turn; 24 employers at once;
    `tests/test_search_budget.py` holds the most requests Find jobs may make);
  - `indeed.py`: openings from Indeed, found by Claude through the person's own Indeed connector from a desk request (the titles and
    town: `indeed_requests`, `give_indeed`) and checked here (`indeed_url`, `plain`, `IndeedBoard.give`); never called by the desk itself;
  - `recommend.py`: ranking;
  - `outcomes.py`: what has worked, from the person's own responses (the "What's working" card, the "worked before" score part);
  - `places.py`: miles from the person's home town (the desk's "Within N miles"), from `data/places.yaml`;
  - `same_job.py`: openings of one employer that are the same job (a chain's, at each store), so "Select recommended" ticks the nearest,
    and one place of a job a day (what was sent, from the tracker: `Tracker.sent_jobs`);
  - `picks.py`: which openings the page would recommend (`hides` and `recommended`, a port of desk.html's `filtered` and
    `toRecommend`: change them together, `tests/test_picks.py` holds the two to each other) and which of those autopilot
    takes, and why it leaves the rest (`for_autopilot`);
  - `autopilot.py`: the day with autopilot on: one search and pick a day (`Autopilot.tick`, on the clock it is given),
    its settings in desk.json, why it does nothing (`why_not`), how it slows and stops itself (from the ledger and the
    history), and `/api/autopilot`; what a restart or a closed browser does to its jobs is pipeline's
    (`_restore_job`, `_fill_again`, `_again_later`);
  - `mail_from.json` (the desk's own folder, not the repo): the sender domains the person named on a job's card, by
    employer; written only by that card's routes (`name_mail_domain`, `forget_mail_domain`), never under a
    placeholder employer name.
  - `mailbox.py`: emailed codes, and the confirmation and password-reset links (one message's checks, `pick`, shared
    with the messages Claude reads in Gmail for the desk's mail requests: `pipeline_mail.MailAsk`, `mail_requests`,
    `give_mail`, and `mailwatch.py`, the `job-apply-wait-mail` watch Claude runs in the background). Where one
    employer's jobs wait on codes together they take turns (`Applier._mail_first`, `_mail_mates`), and which mail each
    may claim is `pipeline_mail._look_in_mail`'s (docs/RULES.md, Passwords); a link's or a reset's wait takes no turn. A job
    waiting for a code the desk reads lets go ahead only jobs whose mail can't be taken for its own: the others aren't
    started (`_sender_wait`, in `_code_hold`, so `_site_free` opens no tab), by `_senders_likely` (unknown counts as
    the same). `_others_code` keeps a look to mail that isn't another job's by the employer its subject names, or by a
    code asked for earlier and not yet typed (`_note_owed`). The waiting jobs' mail is looked at while the desk is full
    (`_until_one_is_done`), once more after its window ends (`_looked_out`). The queue's card lists a held job's reason
    with its own Carry on. `mail_from.json` keeps the sender domains the person named for an employer (`name_mail_domain`, kept to
    that employer); `code_holds.json` keeps the employers held for a code not found or "too many attempts"
    (`_code_hold`) and the codes asked for lately (`_owed`);
  - `tracker.py`: the SQLite tracker;
  - `never_reached.py`: applications recorded as sent that may never have reached the employer (a press versions before
    0.4.81 made on a posting's own page: Home's notice, "Apply again" and "It went in");
  - `report.py`: problem reports;
  - `history.py`: the desk's run history (`runs.jsonl`, the This week window);
  - `tally.py`: where a pass's time goes, in seconds by part (the history line's and the live check's `parts`;
    `nightly_summary.py --timing`);
  - `render.py`: a resume or cover letter as a PDF, and the simple resume the desk makes for someone who has none
    (`simple_resume_html`), with one mark a file of what it was made of (`made-resume/<sha256>.json`);
  - `resume_local.py`: what a resume states, read on this computer (PDF with pypdf, Word's own XML; no network, no
    log of a word of it) into the setup window's empty boxes; what it isn't sure of stays empty, and it never says
    whether a degree was finished;
  - `doctor.py`: the setup check (`job-apply-doctor`, the `doctor` tool);
  - `startup.py`: "Start the Job Desk when I sign in" (Windows, the installed copy: the person's own Run key; a folder that a
    plain command wouldn't start (not the account's own `JOB_APPLY_HOME`, or with none set the usual folder) has a value
    of its own, whose command names it with `--folder`);
  - `updates.py`: whether a newer version is out, and the desk's Update button (the installed copy's download, checksum
    and installer; the plugin copy's two `claude` commands);
  - `datapack.py`: the list updates between versions (the `data-pack` Release; `scripts/data_pack.py` builds it,
    `.github/workflows/data-pack.yml` publishes it), and their schemas.
  - `fixtures.py`: the scrubber.
  - `from_before.py`: the questions on a waiting job's card that the next fill answers by itself (folded into "N more are
    answered from before", each with its answer and Change): only what `autofill.resolve_field` finds, never what a card
    asks each time; it fills, keeps and gives nothing;
  - `page_view.py`: "The page it stopped on", a stopped job's card: the boxes of the page as read at the stop (words
    alone, values taken out), read-only; kept in memory only, served by `/api/page`, never in the
    state, a report or a log;
  - `learned.py`: the step buttons learned from the person's presses (`learned.json`).
  - `agreements.py`: "Agree to these same terms next time" (`agreements.json`): the three sums of a terms box (label,
    terms' element, links), the shipped read list they are looked up in, and the kept fingerprints (RULES.md, Notices
    and attestations). No list, no offer. `formjs.BOX_TERMS_JS` reads the box and says what it couldn't read.
    `scripts/terms_digest.py page.html "label"` prints a saved page's sums for a new entry.
  - `formseen.py`: hashes of the forms the desk got through at each employer (`formseen.json`), so a desk-side stop can say the
    form has changed since.
- `data/companies.yaml` is the default employer list (`semiconductor-az`), and
  `data/lists/*.yaml` holds the others (`phoenix-metro`, `las-vegas`, `hourly-chains`: the chains that hire by the
  hour in the Phoenix area and Las Vegas, ticked for either; `phoenix-hourly-local`: Phoenix's own grocers, Goodwill
  and Scottsdale). A person's own `~/.job-apply/companies.yaml` names lists under `lists:`; the old name
  `phoenix-hourly` is read as both hourly lists (`search.LIST_ALIASES`), so a file that has it loses no employer.
- `data/known_terms.yaml`: the terms texts that were read whole and may be offered "agree next time": `label`, `text`,
  `links` (sha256), `covers` (the card's lines), `read`. Only the allowed kinds, never a waiver or an employer's name;
  never part of the data pack.
- `data/places.yaml`: hand-entered town centres (latitude, longitude) for "Within N miles"; no geocoding. They win
  over `data/us_places.csv`, the Census Bureau's places for the whole US (built by `server/scripts/build_places.py`,
  never edited by hand), which is read only with a state beside the town.
- `data/question_bank.yaml`: the common questions the desk's "Common questions" card asks once (answers go to the
  person's own `answers.yaml` with the entry's pattern). `scripts/question_bank.py <run's artifacts>` lists the
  questions a nightly asked that no entry covers yet. Only questions whose answer is the person's own everywhere.
  A question that isn't one employer's or one job's own, whose answer is the person's own everywhere, becomes a
  common question (the owner's call, Dec 13); the file's "never here" list (relatives or past work at one employer, a
  job's own requirements, consents to a talent community, texts, calls or marketing, an ID number, a legal waiver)
  stays. A new yes or no question is `plain` (a kept Yes never picks "Yes, and ...", nor answers a label with a note
  in it), and a common answer is never given under another person's section.
- How-heard picks: `answers.yaml` keeps each under its question, other employers' and unmarked ones in `earlier`
  (`config.save_answer`; `autofill.heard_wordings` reads which may be tried where, as RULES.md "Remembered answers"
  says). `list_groups.json` in the desk's folder keeps which group of a site's list each entry was seen in
  (`browser_menus._learn_group`), so a picked entry is found inside its group on a later run; safe to delete.
- `data/job_kinds.yaml`: the kinds of hourly work (store, grocery, food, warehouse...) and each kind's job titles: the
  title ideas of the desk's "What and where" window, and the titles added for the kinds a person chose
  (`preferences.job_kinds`). Shipped with the plugin only, never in a list-updates pack. A title added for a chosen
  kind counts for a posting only where the posting is that job (`search.hourly_title_matches`: "Server" never
  recommends a "Windows Server Administrator" or a "Server Technician"; what follows a dash or stands in brackets is
  where the job is, not what it is), nor where the title makes it the job of the one over them ("Lead Cashier", "Stocking
  Coach, Management", unless the kind's title says lead or the like itself), and is never "near" one; `also` gives a title's other spellings ("Janitorial"
  for Janitor). A title in the person's own list is matched as it always was.
- `data/desk_handled.yaml`: the employers where the desk goes all the way (the live check's test applicant reached
  the review page there), for the desk's "Only where the desk goes all the way" switch. Refresh it before a release
  from the last full nightly (`scripts/nightly_summary.py --handled`), plus employers a probe since has taken there.
- `skills/`: the plugin's skills (setup, apply, find-jobs, desk, track-responses,
  interview-prep). Each `SKILL.md` is read whole when its skill loads, so it holds the steps and, in a line each, the
  rules Claude keeps; the rest is in the skill's `references/`, each named there with when to read it
  (`desk/SKILL.md` at most 6,000 characters: `tests/test_skills.py`). Applying is handing the jobs over
  (`desk_apply`); filling in by hand is `apply/references/by-hand.md`, for when the person asks for it or the desk
  can't run. `templates/`: profile and companies templates.


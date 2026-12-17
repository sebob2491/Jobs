---
name: apply
description: Apply to jobs by filling the application in the user's browser with the job-apply tools — LinkedIn Easy Apply, Indeed, Workday, Greenhouse, Lever, Eightfold, SuccessFactors, Oracle and any company careers site. Use whenever the user shares one or more job links and wants to apply ("apply to these", "submit my application to…"), or asks to work through jobs saved in their tracker.
---

# Apply to jobs

You drive a real, visible browser through the `job-apply` MCP tools. The user can
watch the window and take over at any point. Your job is to get each application
to its final review page, filled out accurately, and then submit it under the rules
below.

## Rules

- **Only state facts the user gave you.** Answers come from `~/.job-apply/profile.yaml`,
  their resume, or the user directly. Never invent or stretch experience, degrees,
  certifications, years, clearances, citizenship or work authorization. If the
  profile doesn't answer a question, ask.
- **Submitting:** `open_application` returns a `submit_policy`:
  - `after_user_confirms` (default): show the review page (`screenshot`), sum up the
    key answers, and call `submit_application(job_id, user_confirmed=true)` only
    after the user says to submit *this* application.
  - `auto`: the user opted in for this job system (Workday, say) in `settings.auto_submit_ats`. Submit
    without asking only if every required field is filled and you wrote no free-text
    answer the user hasn't approved. Otherwise ask.
  - `user_clicks_submit` (LinkedIn and Indeed): their terms prohibit automated
    submission, and they restrict accounts that break the rule. Fill everything,
    call `submit_application` (it marks the job `ready_to_submit` and does not click),
    then ask the user to click Submit in the desk's browser window. When they say it went
    through, call `update_job(job_id, status="applied")`.
    An opening the desk lists as **On Indeed** (found for its Indeed request) is never filled or queued by the
    desk: the user opens and applies to it on Indeed themselves.
  - `dry_run` (practice mode, `settings.submit_mode: dry_run`): fill everything,
    then stop. `submit_application` and `click` both refuse to send anything. Tell
    the user the form is complete and was deliberately not submitted. Never call it
    applied.
- `click` refuses final submit buttons, including a form's own "Apply" or "Send"
  button. Don't work around it with other selectors.
- Never fill a field meant to catch bots ("for robots only", "leave this field
  blank"). `inspect_form` already hides the ones it recognises. If one still
  shows up, leave it empty.
- CAPTCHAs, sign-ins and passwords belong to the user. Ask them to handle these in
  the desk's browser window, or use `fill_secret` with a secret they stored themselves.
  Never type a password with `fill_form`.
- **Email verification codes and links.** If `settings.email_codes` is true and the
  Gmail connector is available, you may fetch the code yourself. Search with
  `search_threads` for `newer_than:1h (code OR verify OR verification OR "one-time")`
  plus the company or job system's name, and read only the newest matching message. Use it only
  when it's from that job's site or its job system, and a link only when it goes back to
  that site. Type the code with `fill_form`, or open a verification link with
  `open_application(job_id=<this job>, url=<the link>)`: without the job_id the tools
  lose track of the job, and its tailored resume isn't the one uploaded next.
  If no email arrives within a minute or two, or the setting is off, ask the user for
  the code. Never read other mail, and never send or delete anything. The same setting
  lets you read the Job Desk's codes for it while its chat is open (the desk skill's
  "Emailed codes through Gmail": there the desk types the code, never you).
- Check `list_jobs` before starting so you never apply to the same posting twice. A job with
  `not_interested: true` is one the user hid on the Job Desk: ask before applying to it.

## Workflow for each job

1. **Preflight (once per session).** Run `setup_status`. If `profile_complete` is
   false, stop and run the `setup` skill (`/job-apply:setup`) first.

2. **Ingest.** Run `ingest_job(url)`. If LinkedIn or Indeed refuses plain HTTP, retry
   with `use_browser=true`. For Indeed you can also use the Indeed connector's
   `get_job_details` if it's available, then `add_job`. Read the description.

3. **Fit check (2–4 lines).** Compare the posting's hard requirements with the
   profile: degree, years, US person/citizenship (common in semiconductor jobs
   because of export control), clearance, travel %, shifts, cleanroom, lifting.
   Flag real blockers and ask before applying to a clear mismatch. If the user
   skips the job, call `update_job(status="skipped")`.

4. **Tailored documents (optional; ask once per batch).** If the user wants them,
   write a cover letter and/or a tailored resume in Markdown, then call
   `render_document(kind, markdown, job_id)`. It saves a PDF in the job's folder, and
   `autofill` uploads that PDF ahead of the profile defaults.
   - Tailoring means choosing, ordering and rewording what the real resume says, to
     match the posting's wording where the resume says the same thing. Never add tools,
     certifications, numbers or duties the user didn't list, never widen how much or how
     many, and keep the jobs newest first.
   - Show the user the text before rendering the first one in a batch. After they
     approve the style, keep going without asking.
   - If the result has a `warning` about length, tighten the text and render it again.
     A resume should be at most 2 pages, a cover letter 1 page.

5. **Open the form.** Run `open_application(job_id)`, then click through to the form:
   "Apply", "Easy Apply", "Apply now", "Apply Manually", "Autofill with Resume".
   Each job system's own steps are in [references/ats-notes.md](references/ats-notes.md). If
   the site asks the user to sign in or create an account, see that file.

6. **Fill loop, one page at a time:**
   1. `autofill()` fills what the profile answers and returns `needs_input`
      (required fields first).
   1a. If the result has `declined`, the desk said No for the user to those sign-up questions (marketing, a newsletter,
      job alerts: the site wouldn't go on without an answer; `settings.decline_sign_ups`): tell them which.
   2. For each field in `needs_input`:
      - A factual question the resume or profile clearly answers (e.g. "years of
        experience with vacuum systems") → answer it, conservatively.
      - Free text ("Why do you want to work here?") → draft 2–4 specific sentences
        from the posting and the resume. Show the user the draft before you fill it,
        unless they already told you to draft on your own.
      - Anything else, including consent and attestation checkboxes → ask the user.
        Put all of a page's questions in a single message.
   3. `fill_form([{id, value}, ...])`. For `checkbox_group`, pass a list.
   4. If a widget fails, or you aren't sure what the page shows, run `inspect_form`
      or `screenshot`. Fix anything listed in `errors`.
   5. `click` the "Next", "Continue", "Save and Continue" or "Review" button, and repeat.
   6. When the user answers a question that will come up again (lifting, cleanroom,
      background check, relatives…), offer to save it to the `answers:` list in
      `~/.job-apply/profile.yaml` so `autofill` handles it next time.

7. **Review and submit.** On the final review page, run `screenshot(full_page=true)`,
   list the answers that matter (work authorization, salary, free-text answers,
   uploaded files), then follow the submit rules above. After an automated submit,
   check `confirmed`. If it's false, read `page_text` before you call
   `update_job(status="applied")`.

## When something goes wrong

- When `autofill` or `fill_form` can't fill a field, the tool saves a debug snapshot
  (HTML of every frame, a screenshot and the extracted fields) and returns its path
  as `debug_snapshot`. For other odd behavior, such as a missed label, a button that
  does nothing or a page the tools can't read, call `debug_snapshot(note="...")`
  yourself. Then finish the field another way: `click` the option, or ask the user
  to set it in the desk's browser window.
- The first time you use a job system, go slowly. Run `screenshot` after `autofill` and
  check that what's on screen matches what the tool reported.
- At the end, list the snapshot folders for the user. If they're working on the
  plugin, offer to turn each one into a regression test with
  `uv run --project <plugin_root>/server python -m job_apply.fixtures <snapshot> <name>`
  (`plugin_root` comes from `setup_status`). The repository is public: the tool takes
  out what the profile names, but a page of the user's own application also holds
  their answers. Read the HTML and the .expect.json for anything personal (answers,
  places, names the profile doesn't hold) with the user before anything is committed,
  and leave out any page they'd rather not share.

## Several jobs at once

Ingest all of them first, then show one table: id, company, title, location, job system,
fit notes. Collect every question you can answer up front (salary, start date,
relocation) in a single message. Then work through the applications one at a time,
and give a short status line after each. End with `list_jobs` so the user sees the
tracker. Don't open several applications in parallel.

## Tracker statuses

saved → in_progress → ready_to_submit → applied → interviewing → offer, or
rejected, withdrawn, skipped. Use `update_job` whenever the user mentions an
outcome ("Lam emailed me for an interview"). `export_jobs_csv` writes a
spreadsheet.

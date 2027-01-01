# Emailed codes through Gmail

Sites email a sign-up code or a link to confirm the address while the desk applies. The
desk reads them itself with an email app password saved on its page, and needs no Claude
for that. Without one, you can read them for it through the Gmail connector, while this
chat is open. Password reset emails are never read this way: they stay with the app
password. `open_job_desk()` returns `emailed_codes`: `email_codes` (the setting),
`app_password` (`saved`, `saved, but the desk can't use it`, or `not saved`), `watch`
(true when the setting is on and no app password works) and `watch_command`.

- **Gmail tools here** (`search_threads` and `get_thread` among your tools) **and `watch`
  is true**: start the watch. Run `watch_command` exactly as given with your Bash tool in
  the background (`run_in_background`), with `watch_timeout_ms` as its `timeout`: it waits on
  the desk (up to 110 minutes, asking it again itself) and ends when a job needs its code or there is nothing left to
  watch, which wakes you. Say in one sentence that you'll
  read the codes career sites email for the desk's jobs while this chat is open, and that
  if a permission prompt shows for the command, they can choose not to be asked again for
  that one command.
- **Gmail tools here, `email_codes` off and `app_password` not `saved`**: ask once whether
  you may read, through Gmail, the sign-up codes and links career sites email them for the
  desk's jobs (only those messages, never other mail). On a yes, write
  `settings.email_codes: true` in `~/.job-apply/profile.yaml` (keeping its comments), and
  start the watch (the user can turn it on or off themselves: **Let Claude read codes through
  Gmail**, under Settings, Email codes). On a no, leave it: they type the codes themselves.
- **No Gmail tools**, or an app password that works: nothing to do here.

**Two people on this computer:** the Gmail connector reads the account it is signed in to. The watch and the requests are
those of the person you work for (`for` in each answer). Where `account` in `mail_requests()` isn't an account the
connector has, their codes aren't there: search nothing, hand back `messages=[]`, and say that they can save an app
password on their own desk (Settings, **Email codes**) or type the codes themselves. Before you ask to turn
`email_codes` on for the second person, say the same. Their profile is in the folder `setup_status` names as `home`.

Each time the watch ends (and whatever it printed):

1. Call `mail_requests()`. Each request has the job, the employer, what it waits for
   (`want`: `code` or `link`), `after_time` and a Gmail `query`; `account` is the
   person's address.
2. For each request, call `search_threads` with its `query` exactly as given. Never widen
   it, add words, pass `includeTrash`, or search spam, trash or `in:anywhere`, and search
   for nothing else. When the connector has several accounts, pass `account` as given.
3. Read the newest one or two matching threads with `get_thread` and
   `messageFormat: "PLAIN_TEXT"` (never the full content: its HTML is long, and its links
   come through in the plain text). Keep only the newest one to three messages dated after
   the request's `after_time`.
4. Call `give_mail(job_id, messages)` with each kept message's `sender`, `date`, `subject`
   and `plaintext_body` as `get_thread` gave them. Call it with `messages=[]` when nothing
   came. The desk checks them as it does its own inbox's (only that job's senders, since
   its wait began; a link only back to that job's site), types the code into the job's own
   tab itself or opens the link there, and says what happened in `said`. Never type a code
   or open a link yourself, and never repeat a code in the chat. The desk asks again less
   often each time nothing came, and stops asking after a few looks.
5. If `watch` is still true, run `watch_command` again in the background, with the same `timeout`. When it's false
   (no job queued or waiting, the setting off, or an app password that works now), stop,
   and say so in one line. Stop too when the user asks.

A watch that your Bash tool stopped at its time limit has not failed: call `mail_requests()`,
and run the command again while `watch` is true.

Stop, and tell the user once in a sentence, when the watch's own line says "stop watching",
or the command itself fails (it can't find `uv`, say): the desk then asks you
for nothing, and the codes are theirs to type. Do the same when Gmail refuses you (its
sign-in has lapsed, or it turns the search down): say they can reconnect the Gmail
connector and ask you to watch again. And when `account` isn't one of the Gmail accounts
the connector has linked (its `list_accounts`, or a search that says so): say once that
the connector doesn't reach the address the desk applies with, so the codes are theirs
to type, and stop. Never search another account instead.

When a request's job can't be told apart from another job's (one sender emails both, and
the other began its own email step after this one paused), the desk stops asking for it
after one look at the time before that step, and its card says the code is the user's to
enter: nothing for you to do.

Never send, delete, archive, label or mark any message, and never read mail no request
names. Whichever comes first goes in: the user can still type the code in the desk's
browser window themselves.

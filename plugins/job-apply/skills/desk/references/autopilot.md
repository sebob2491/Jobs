# Autopilot

A switch on the desk's page (Settings, Applying, **Let the desk find, fill and send applications by itself, every
day**), off unless the user turns it on. Once a day the desk searches, fills up to the day's limit (10, set there;
never over 25) of the openings that fit, at most 2 to one employer in 7 days, and leaves them on Home. It sends by
itself only after the user checked one it filled and pressed **Submit, and send the next ones for me** (which turns **Submit for me**
on), and only an application the look before a send found nothing on. Until that first check it also leaves the user
any step's button that may itself send the application (the page doesn't say whether another step follows), and after
it whenever it couldn't send that one just then (Submit for me off, the queue paused, a limit reached, a job filled
again after a restart): the job's card says so, and their Submit there presses it. Where that only goes on to the next
step, the card waits for them again, and **Carry on** has the desk fill that step (a button there that may send it waits for them again). It never takes a LinkedIn or Indeed opening or
one the user added, never gets past a bot check, and stops sending after 3 sends in a day with no confirmation (an application a step's button may have sent counts as one, in the limits too). While two days' worth of its
jobs wait for the user, it picks no more. A job marked skipped, or applied to, with `update_job` is not sent. After a
restart it goes on with the jobs it had begun (5 at most; the others wait on their cards), but one that may have gone in already (a step's button was pressed, by the desk or
by the user in its window, and no further step showed) is never filled again by itself: its card asks the user to check.
The same holds for the user's own jobs, unless the page said another step follows. After their **Carry on** there, or on any job a restart
left on a card, the desk fills it up to the button that may send it, a step's **Continue** too, and leaves that one to them.

To say how it stands, read what the page says: Home's line ("Autopilot is on. Next: tomorrow at 9:00 AM. Today: 4
sent, 1 being filled, 2 in the queue. 3 wait for you.", or why it isn't running) and Settings, Applying. `desk_history()` says what
the desk did. **Claude never turns autopilot on and never presses "Submit, and send the next ones for me"**, whatever
it is asked and however it could (the browser tools, the desk's address): both are the user's own presses on the
desk. Say where the switch is, and leave it to them.

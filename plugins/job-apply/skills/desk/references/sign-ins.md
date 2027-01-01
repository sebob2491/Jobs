# Sign-ins, accounts, passwords and bot checks

- **On a card**: sign-ins, bot checks, CAPTCHAs and emailed codes. The user deals with these in the
  desk's browser window, and the desk carries on by itself once the page moves past them. A
  link a site emails to confirm the address opens in the user's usual browser, which
  leaves the desk's tab where it was: the user reloads that tab after opening the link.
  The queue waits while the user works in that tab. After 5 minutes with nothing
  happening there, the other jobs go ahead, and the desk picks the job up again once
  its tab is past the pause. With an email app password saved under **Settings, Email codes**
  (`email_password`, for the profile's email address; **Test it now** there checks it), the desk reads the code or link
  from the inbox itself. It reads only mail from that job's site or its job system,
  sent after the wait began (or in the two minutes before), read-only (the inbox, and its
  Spam folder when the inbox has none), and never presses a button labelled Submit. Never
  ask for that password in the chat either: it goes into the desk page. Without one, with
  `settings.email_codes` on (**Let Claude read codes through Gmail**, Settings, Email codes) and the Gmail connector here, you read it for the desk through
  Gmail while this chat is open (see [gmail.md](gmail.md)), and the job's
  card says "Claude is looking in your Gmail for the code".
- **Settings, Accounts and passwords** keeps one password per job system (**Make my passwords** makes a strong one for each that has none; **Type my own** saves one typed): Workday, SuccessFactors, iCIMS,
  ApplicantStack, UKG Pro, Infor, Taleo (Kforce's; where Taleo asks for a user name, the desk
  uses the profile email as it) or NEOGOV (governmentjobs.com: one account for every public agency there). The page names, by each system, the employers on the
  user's own lists that use it (on the semiconductor list, Workday has 15 of them; on the
  Phoenix list, 27). Each job system has its row, saying whether the desk made its password or the user typed it (and, on a desk opened on its own, Show and Copy), and the card's count says how many of
  them are. Each employer has its own account. With a password saved, the desk signs in by itself
  (pressing the sign-in form's own button, whatever it reads: SuccessFactors' says "Submit")
  and creates the account from Create Account forms (email, password, name and country from
  the profile; it ticks the site's terms, never a newsletter, and a consent to be considered for
  other open positions only when the site won't make the account without it; it presses the button; a
  picture code stays the user's; the form's security questions come up on the job's card, go into that
  form alone and are never remembered, logged or sent to Claude, and the desk presses the button once
  they're in). If the password doesn't sign in, then with the email app
  password saved the desk first resets that employer's password to the saved one through
  the site's "Forgot password" email; when the site says it has no account for the email,
  or no reset email comes in 3 minutes (the other jobs carry on meanwhile), or the reset isn't
  one the desk can do (a security question stays the user's), it opens the
  site's Create Account form ("Create an account", "Register", "Don't have an account
  yet?") and creates the account. Without the inbox it tries Create Account first, and
  asks for the reset (the user opens the emailed link) where the site says the email already
  has an account, or where the password still doesn't sign in after Create Account. It presses
  Create Account once per job, and a sign-in with a refused password twice at most (once more
  after a reset or an account it made), so the account isn't locked; then the desk card says what
  the site said. It prefers a reset email that came after it asked for the reset (one from just
  before only after a short wait, the two clocks may be apart; one from well before, an earlier
  reset's, never), and opens each reset link once. Where the reset
  page says its link expired or the password was used before, or the only email's link was opened
  already, or the saved password still doesn't sign in after the reset, the job stops on a sign-in
  card that says so, and no new account is made there. A Carry on the user presses on that sign-in card tries the saved password once more
  (after they reset it to that by hand, say; from a spent link's page the desk goes back to the
  sign-in first); a Carry on pressed on any other card doesn't. An account
  there from before that was never verified (the site refuses the sign-in with "Verify your account
  before you sign in") isn't reset: with the email app password saved the desk presses the site's
  "Resend Account Verification" once and opens the new email's link, then signs in; without it the
  card names that button for the user.
  `settings.manage_accounts: false` (the user's **Make my accounts** switch, Settings, Applying) leaves all of this to the user (the desk fills
  in Create Account for them to finish); practice mode never creates an account. A password is only typed into its
  own system's addresses. The user types it into the desk page; never ask for it in the
  conversation.

## Bot checks

When a site shows Cloudflare's "Just a moment…", a CAPTCHA or a "verify you are human"
page, the desk pauses that job and waits for the user to pass the check (its card says so; the
tab comes up when they press Show in browser or Start, and by itself only with `quiet_browser`
off). While one job waits on a check, no other job at that site or employer starts, and the
desk's notice for checks waits until nothing else is being filled, then says how many wait.
The card also offers Open the posting, to apply in their own browser if the check keeps coming back. It never tries to get around one: no disguising the browser, no
CAPTCHA-solving services. The desk's browser window keeps its own profile in
`~/.job-apply/browser` (`browser-msedge` when Edge stands in for Chrome), so a site
checked once usually lets it through for a while. If
a site refuses automated browsers altogether (TSMC's careers site has), the user
applies there in their everyday browser, or finds the same posting on Indeed.
